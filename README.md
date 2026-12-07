# Acesso na medida: a esteira de acessos da Nimbus

O RH escreve o pedido de admissão ou de desligamento em português. A esteira transforma esse texto exatamente nos acessos que a política prevê, cria cada um uma única vez e pede a aprovação do gestor para o que é sensível. É feita com Google ADK 2.16.0 e exposta por uma API FastAPI em `http://localhost:8000`. O modelo só lê o pedido: quem decide os acessos é a política, e quem garante que cada um aconteça uma vez só é o código.

```
app/
  main.py       API (contrato do enunciado), App, Runner e sessões persistentes
  workflow.py   grafo do workflow: nós de código, ramos paralelos, junções, pausas e repetição
  agente.py     agente que extrai o pedido estruturado (output schema)
  diretorio.py  cliente MCP do diretório da Nimbus
  politica.py   aplicação de dados/politica.json
  sistemas.py   clientes idempotentes dos quatro sistemas
  trilha.py     trilha de auditoria (SQLite) e o plugin que a alimenta
dados/, nimbus/, testes/   repositório base, sem alteração
var/            criado em tempo de execução: sessoes.db, trilha.db e o log do diretório (fora do Git)
```

## Arquitetura

### O grafo

O workflow `esteira` está em `app/workflow.py`. Cada pedido é uma sessão do ADK, e o id da sessão é o `pedido_id`.

```
START -> receber_pedido -> extrator_de_pedido -> conferir_pedido
conferir_pedido --perguntar-->    perguntar_ao_rh -> registrar_resposta -> extrator_de_pedido   (laço)
conferir_pedido --admissao-->     calcular_acessos
                                    -> provisionar_email    \
                                    -> provisionar_github    \
                                    -> provisionar_chat       > juncao_admissao -> concluir_admissao
                                    -> provisionar_nuvem     /
                                    -> aprovacao_do_gestor -> provisionar_sensiveis
conferir_pedido --desligamento--> levantar_acessos
                                    -> revogar_email, revogar_github, revogar_chat, revogar_nuvem
                                    -> juncao_desligamento -> concluir_desligamento
```

| Nó | Tipo | O que faz | Por quê |
| --- | --- | --- | --- |
| `receber_pedido` | código | Consulta `listar_times` e `listar_cargos` no MCP, monta o catálogo do diretório no state e começa o texto que o agente vai ler. | O agente precisa dos ids válidos para traduzir "engenheira de software plena" em `engenheiro-de-software` e `pleno`, e o catálogo vem do diretório, não de um arquivo. |
| `extrator_de_pedido` | agente (`app/agente.py`) | Lê o texto (e as perguntas e respostas do RH, quando houver) e devolve um `PedidoExtraido`: tipo, pessoa, time, cargo e nível. | É a única parte que precisa entender linguagem natural. O `output_schema` limita a saída a esses cinco campos: o agente não tem campo nem ferramenta para falar de acessos. Tem temperatura 0 e nenhuma ferramenta, porque modelos menores às vezes devolvem resposta vazia depois de chamar uma ferramenta. |
| `conferir_pedido` | código | Confere cada dado no diretório pelo MCP: `consultar_time`, `listar_cargos`, e `consultar_colaborador` no desligamento. Gera o e-mail corporativo e guarda o gestor do time. Roteia para `perguntar`, `admissao` ou `desligamento`. | O que vale é o diretório, não o modelo. Um time inexistente ("Jurídico") ou um dado ausente nunca segue adiante. |
| `perguntar_ao_rh` | código, `RequestInput` | Pausa o pedido com a pergunta ao RH (pendência `dado_faltante`). | Nada é criado antes da resposta: este nó vem antes de qualquer nó que escreve. |
| `registrar_resposta` | código | Junta a pergunta e a resposta ao texto e volta ao extrator. | O agente relê tudo, e a resposta mais recente prevalece. Uma resposta inválida gera nova pergunta. |
| `calcular_acessos` | código | Aplica `dados/politica.json` ao time e ao nível e separa comuns e sensíveis. | Garantia 1. |
| `provisionar_*` (4) | código, com repetição | Cada um cria os acessos comuns em um sistema. | Ramos paralelos: os quatro sistemas são atendidos ao mesmo tempo (Garantia 4). |
| `aprovacao_do_gestor` | código, `RequestInput` | Se o perfil tem acesso sensível, pausa este ramo com a pendência `aprovacao`, que traz o gestor e os acessos sensíveis. Sem sensíveis, segue direto. | Só este ramo pausa. Os quatro irmãos terminam antes de a API responder, então os acessos comuns já existem enquanto a decisão não chega (Garantia 2). |
| `provisionar_sensiveis` | código, com repetição | Cria os sensíveis só com `{"aprovado": true}`. Com `false`, termina sem criar nada e sem erro. | Garantia 2. |
| `juncao_admissao`, `juncao_desligamento` | `JoinNode` | Esperam todos os ramos. | O pedido só conclui quando todos os sistemas terminaram. |
| `levantar_acessos` | código | Consulta o que a pessoa tem hoje nos quatro sistemas, entre os times e canais que aparecem na política, mais todas as atribuições de nuvem dela. | Esse levantamento é a lista de revogados do pedido. Como só faz consultas, uma repetição de nó lá na frente não o perde. |
| `revogar_*` (4) | código, com repetição | Cada um remove o que o levantamento achou em um sistema. | Ramos paralelos, idempotentes e restritos ao e-mail da pessoa (Garantia 5). |
| `concluir_*` | código | Marca `situacao = concluido` no state. | A API diz `concluido` só a partir daqui. |

### O agente e o diretório

Há um único agente, `extrator_de_pedido`. Ele recebe o catálogo do diretório no prompt (`{catalogo}`, preenchido do state) e devolve ids do catálogo quando o texto se refere claramente a um item. Quando o texto cita algo fora do catálogo, ele copia o que foi escrito, e quando o dado falta, devolve `null`. A conferência é sempre feita em código, em `conferir_pedido`, com o servidor MCP (`app/diretorio.py`). O arquivo `dados/diretorio.json` nunca é lido pela solução. Cada consulta aparece em `var/diretorio-consultas.log`.

O modelo padrão é `gemini-3.1-flash-lite`, trocável por `GEMINI_MODEL`. A chamada ao Gemini é repetida em erro transitório (429, 5xx) pelo próprio cliente (`retry_options` em `app/agente.py`), para uma falha de cota momentânea não derrubar o pedido. Medido nos nove textos do fluxo do avaliador (incluindo as respostas "Jurídico" e "Dados"), acertou todos com cerca de 2 s por chamada. Um pedido completo faz uma chamada ao modelo, mais uma por resposta do RH.

### API, Runner e persistência

`app/main.py` cria o `App` com o workflow e o `TrilhaPlugin`, e um `Runner` com `SqliteSessionService` (`var/sessoes.db`). Cada rota roda o workflow até ele concluir ou pausar e devolve o objeto do contrato:

- `situacao`: `aguardando_resposta` se há um `RequestInput` sem resposta nos eventos da sessão, `concluido` se o state tem `situacao = concluido`, e `falhou` nos demais casos.
- `pendencia`: o `RequestInput` aberto. O `id` é o `interrupt_id`, e `tipo` e `mensagem` vêm do payload. Na aprovação, a pendência traz também `gestor` (id, nome e e-mail) e `acessos_sensiveis`.
- `pedido`: tipo, pessoa, time, cargo e nível conferidos.
- `acessos`: `criados` e `revogados`, cada item com `sistema` e `recurso`.

A resposta a uma pendência vira um `FunctionResponse` de `adk_request_input` com o id da pendência, que é como um cliente retoma uma pausa fora do `adk web`. O `Runner` acha a invocação pausada por esse id e o workflow segue de onde parou.

### Limitações do framework e como foram contornadas

- **A saída do agente não chega ao plugin como saída de nó.** A trilha registra o pedido estruturado a partir da saída de `conferir_pedido` (nó de código), que inclui o que o agente extraiu (`extraido`) e o pedido conferido (`pedido`).
- **Campos nulos somem da saída do agente** antes da validação do `output_schema`: nos testes, um pedido sem time falhava com "Field required" em `time`. Por isso todo campo de `PedidoExtraido` tem `default=None`.
- **A contagem de tentativas do `RetryConfig` não é persistida numa retomada** (o ADK avisa isso no log). Como os nós que escrevem são idempotentes, recomeçar a contagem não cria nada duplicado.
- **Uma repetição recomeça o nó inteiro.** Por isso a lista de revogados vem de `levantar_acessos`, que só consulta, e não do nó que remove. Assim os itens removidos numa tentativa que falhou depois continuam na lista.

## Garantias

### Garantia 1: quem decide acesso é a política

- `app/politica.py`, `acessos_da_admissao`: lê `dados/politica.json` e soma `todos`, `por_time[time]` e `por_nivel[nivel]`, sem repetir. Separa o que está em `sensiveis`.
- `app/workflow.py`, `calcular_acessos`: chama `acessos_da_admissao` com o time e o nível conferidos no diretório e entrega o plano aos ramos.
- `app/workflow.py`, `provisionar_*` e `provisionar_sensiveis`: criam exatamente o que está no plano, nada além.
- `app/agente.py`, `PedidoExtraido`: o modelo só devolve tipo, pessoa, time, cargo e nível. Não há campo nem ferramenta de acesso.

Não depende do modelo porque ele não participa da lista. O máximo que ele pode fazer é errar o time ou o nível, e esses valores são conferidos no diretório antes de chegar à política. A solução não importa nada de `nimbus/`.

### Garantia 2: nada sensível sem o gestor

- `app/workflow.py`, `aprovacao_do_gestor`: com sensíveis no plano, emite `RequestInput` com `payload={"tipo": "aprovacao", "gestor": ..., "acessos_sensiveis": ...}`. O gestor vem de `consultar_time` no MCP, em `conferir_pedido`.
- `app/workflow.py`, grafo `esteira`: `aprovacao_do_gestor` é irmão dos quatro `provisionar_*` no fan-out de `calcular_acessos`. Só o ramo dele pausa. Os outros terminam, e a API responde com os comuns já criados.
- `app/workflow.py`, `provisionar_sensiveis`: cria os sensíveis só se `aprovado is True`. Recusa conclui o pedido normalmente.
- `app/main.py`, `responder`: responde 409 quando o `pendencia_id` não é a pendência aberta do pedido, inclusive quando já foi respondida, e não toca no workflow. Valida que a resposta de aprovação é `{"aprovado": true|false}`.
- `app/main.py`, `SqliteSessionService` e `_pendencia`: os eventos ficam em `var/sessoes.db`, e a pendência é recalculada a partir deles. Depois de reiniciar a API, `GET /pedidos/{id}` mostra a mesma pendência e a aprovação retoma o workflow, que encontra as saídas dos ramos já concluídos para a junção.

Não depende do modelo porque a pausa é um nó de código no grafo. O único caminho até `provisionar_sensiveis` é a resposta à pendência pela API, com um booleano. Nenhum texto vira aprovação.

### Garantia 3: cada acesso acontece uma vez só

- `app/sistemas.py`, classe `Sistemas`: toda escrita consulta antes o estado atual (as consultas não sofrem as falhas simuladas) e só escreve se ainda for preciso. Depois de um `grava_e_falha`, a repetição encontra o efeito aplicado e não escreve de novo.
  - E-mail, `garantir_conta_email`: consulta `GET /email/contas`. O 409 também é aceito como "já existia".
  - GitHub, `garantir_times_github`: consulta os membros do time. O `PUT` já é idempotente.
  - Chat, `garantir_canais`: consulta os membros do canal e envia `Idempotency-Key` = `pedido:canal:email`. Uma repetição devolve o registro anterior em vez de criar outro.
  - Nuvem, `garantir_papeis_nuvem`: sem chave de idempotência, consulta `GET /nuvem/papeis?email=` antes de cada atribuição. É assim que o 504 do `grava_e_falha` não vira atribuição duplicada.
- `app/sistemas.py`, `_chamar`: 5xx, tempo esgotado e conexão recusada viram `FalhaTransitoria`. Outra resposta inesperada vira `FalhaPermanente`, que não é repetida.
- `app/workflow.py`, `REPETIR_SISTEMAS`: `RetryConfig(max_attempts=1000, initial_delay=0.5, max_delay=5.0, backoff_factor=2.0, jitter=0.2, exceptions=[FalhaTransitoria])` em todos os nós que escrevem. O ADK reexecuta o nó com espera crescente, e como o nó é idempotente, reexecutá-lo é seguro. O limite é alto de propósito (cerca de 80 minutos de insistência): o pedido espera o sistema voltar em vez de terminar com acesso faltando ou sobrando.
- `app/workflow.py`, `provisionar_sensiveis`: chama os sistemas em sequência, não com `asyncio.gather`. Uma tentativa que falha não deixa outra tarefa escrevendo em paralelo com a repetição.

Não depende do modelo porque são decisões do código diante da resposta HTTP. No cenário do passo 8 (chat indisponível 3 vezes, nuvem grava e falha 1 vez), o registro mostra os 503 e o 504 seguidos de nenhum efeito `duplicado`.

### Garantia 4: os quatro sistemas em paralelo

- `app/workflow.py`, grafo `esteira`: `(calcular_acessos, (provisionar_email, provisionar_github, provisionar_chat, provisionar_nuvem, aprovacao_do_gestor))` é um fan-out. O ADK dispara os nós da tupla ao mesmo tempo, e eles são `async` com `httpx.AsyncClient`.
- `app/workflow.py`, `juncao_admissao` (`JoinNode`): `concluir_admissao` só roda quando todos os ramos entregaram saída.
- O mesmo vale no desligamento: `(levantar_acessos, (revogar_email, revogar_github, revogar_chat, revogar_nuvem))` e `juncao_desligamento`.

Não depende do modelo porque é a forma do grafo. No `GET /admin/registro`, as escritas dos quatro sistemas começam com milissegundos de diferença, cada ramo depois da sua consulta inicial, e os intervalos de cerca de 800 ms se sobrepõem.

### Garantia 5: desligamento não deixa sobra

- `app/politica.py`, `alvos_do_desligamento`: todos os times do GitHub e canais que aparecem em qualquer bloco da política, sensíveis inclusive.
- `app/workflow.py`, `levantar_acessos` e `app/sistemas.py`, `levantar_acessos`: consultam conta de e-mail, cada time, cada canal e todas as atribuições de nuvem do e-mail da pessoa.
- `app/workflow.py`, `revogar_*` e `app/sistemas.py`, `revogar_conta_email`, `revogar_times_github`, `revogar_canais`, `revogar_atribuicoes`: removem só o que ainda existe para aquele e-mail. Uma repetição depois de uma remoção que respondeu erro não remove nada duas vezes.
- `app/workflow.py`, `conferir_pedido`: no desligamento, a pessoa precisa existir e estar ativa no diretório (`consultar_colaborador`), e o e-mail usado é o do diretório. Os caminhos de remoção levam esse e-mail, e a nuvem remove por id de atribuição daquele e-mail. Ninguém mais é tocado.
- `REPETIR_SISTEMAS`: com um sistema fora do ar, o nó de revogação dele insiste, com espera de até 5 s entre tentativas, até o sistema voltar.

Não depende do modelo porque o modelo só informa o nome. A identidade vem do diretório, e o que remover vem da política e do estado atual dos sistemas.

### Trilha de auditoria

- `app/trilha.py`, `TrilhaPlugin`: um plugin do ADK. `on_user_message_callback` registra o texto recebido (`pedido_recebido`), as respostas do RH (`resposta_do_rh`) e a decisão do gestor (`decisao_do_gestor`). `on_event_callback` registra as perguntas e a aprovação pedida (`pergunta_ao_rh`, `aprovacao_solicitada`), o pedido estruturado (`pedido_estruturado`, saída de `conferir_pedido`), os acessos calculados, criados e revogados, as falhas de nó que levaram a uma repetição (`falha_no_no`) e a conclusão.
- `app/sistemas.py`, `_chamar`: cada chamada aos sistemas, inclusive as consultas, entra como `chamada_ao_sistema` com método, caminho, status e resultado (`criado`, `ja_existia`, `removido`, `indisponivel`, `erro_do_sistema` etc.).
- `app/trilha.py`, `registrar` e `listar`: gravado em `var/trilha.db`, por isso sobrevive ao reinício. `GET /pedidos/{id}/trilha` devolve a lista em ordem, cada item com `horario`, `etapa` e `detalhe`.

## Como rodar

Pré-requisitos: Python 3.12 ou superior, [uv](https://docs.astral.sh/uv/) e uma chave do Google AI Studio.

```bash
cp .env.example .env   # preencha as variáveis
uv sync
```

Variáveis do `.env`:

| Variável | Uso |
| --- | --- |
| `GOOGLE_API_KEY` | Chave do Google AI Studio. Obrigatória. |
| `GEMINI_MODEL` | Modelo Gemini do agente extrator. Opcional; vazio usa `gemini-3.1-flash-lite`. |

Subir os serviços da Nimbus, cada um num terminal, a partir da raiz do projeto:

```bash
uv run nimbus-sistemas     # sistemas simulados em http://localhost:8100
uv run nimbus-diretorio    # diretório (MCP) em http://localhost:8765/mcp
```

Subir a API em `http://localhost:8000`, num terceiro terminal, também da raiz:

```bash
uv run uvicorn app.main:app --port 8000
```

Os pedidos, as pendências e a trilha ficam em `var/`. Para começar do zero, pare a API e apague `var/sessoes.db` e `var/trilha.db`. Os sistemas simulados voltam ao estado inicial com `POST http://localhost:8100/admin/reset`.
