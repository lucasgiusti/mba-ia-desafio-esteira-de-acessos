"""Clientes dos quatro sistemas da Nimbus, com cada escrita idempotente.

Toda operação segue o mesmo roteiro: consulta o estado atual (as consultas não
sofrem as falhas simuladas), escreve só se ainda for preciso e, quando o sistema
oferece, usa o próprio mecanismo de idempotência. Assim uma repetição, depois de
uma chamada que gravou e respondeu erro, encontra o efeito já aplicado e não
escreve de novo.

Falha transitória (5xx, tempo esgotado, conexão recusada) vira `FalhaTransitoria`,
que a política de repetição dos nós do workflow trata. Qualquer outra resposta
inesperada vira `FalhaPermanente` e não é repetida.
"""

import logging
from typing import Any

import httpx

from app import trilha

URL_SISTEMAS = "http://localhost:8100"
TEMPO_LIMITE = httpx.Timeout(30.0)

logger = logging.getLogger("esteira.sistemas")


class FalhaTransitoria(Exception):
    """O sistema não respondeu com sucesso, mas pode responder numa nova tentativa."""


class FalhaPermanente(Exception):
    """O sistema respondeu algo que repetir não resolve."""


def acesso(sistema: str, recurso: str) -> dict[str, str]:
    return {"sistema": sistema, "recurso": recurso}


class Sistemas:
    """Chamadas aos sistemas em nome de um pedido; cada uma vai para a trilha."""

    def __init__(self, pedido_id: str) -> None:
        self.pedido_id = pedido_id

    async def _chamar(
        self,
        sistema: str,
        metodo: str,
        caminho: str,
        *,
        aceitos: dict[int, str],
        json: Any = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Faz a chamada, registra o resultado e devolve a resposta se o status é aceito."""
        detalhe: dict[str, Any] = {"sistema": sistema, "metodo": metodo, "caminho": caminho}
        if json is not None:
            detalhe["corpo"] = json
        if headers:
            detalhe["cabecalhos"] = headers
        try:
            async with httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=TEMPO_LIMITE) as cliente:
                resposta = await cliente.request(metodo, caminho, json=json, params=params, headers=headers)
        except httpx.HTTPError as erro:
            detalhe.update(status=None, resultado="sem_resposta", erro=repr(erro))
            self._registrar(detalhe)
            raise FalhaTransitoria(f"{sistema} {metodo} {caminho}: {erro!r}") from erro

        status = resposta.status_code
        if status in aceitos:
            resultado = aceitos[status]
        elif status >= 500:
            resultado = "indisponivel" if status == 503 else "erro_do_sistema"
        else:
            resultado = "recusado"
        detalhe.update(status=status, resultado=resultado)
        self._registrar(detalhe)

        if status in aceitos:
            return resposta
        if status >= 500:
            raise FalhaTransitoria(f"{sistema} {metodo} {caminho}: {status}")
        raise FalhaPermanente(f"{sistema} {metodo} {caminho}: {status} {resposta.text}")

    def _registrar(self, detalhe: dict[str, Any]) -> None:
        trilha.registrar(self.pedido_id, "chamada_ao_sistema", detalhe)
        logger.info("pedido %s: %s", self.pedido_id, detalhe)

    # E-mail: recusa duplicado com 409

    async def _contas_email(self) -> list[str]:
        resposta = await self._chamar("email", "GET", "/email/contas", aceitos={200: "consultado"})
        return resposta.json()["contas"]

    async def garantir_conta_email(self, email: str) -> list[dict[str, str]]:
        if email not in await self._contas_email():
            await self._chamar(
                "email",
                "POST",
                "/email/contas",
                json={"email": email},
                aceitos={201: "criado", 409: "ja_existia"},
            )
        return [acesso("email", email)]

    async def revogar_conta_email(self, email: str) -> None:
        if email in await self._contas_email():
            await self._chamar(
                "email", "DELETE", f"/email/contas/{email}", aceitos={204: "removido", 404: "nao_encontrado"}
            )

    # GitHub: idempotente por natureza

    async def _membro_do_time(self, time: str, email: str) -> bool:
        resposta = await self._chamar(
            "github", "GET", f"/github/times/{time}/membros", aceitos={200: "consultado"}
        )
        return email in resposta.json()["membros"]

    async def garantir_times_github(self, email: str, times: list[str]) -> list[dict[str, str]]:
        for time in times:
            if not await self._membro_do_time(time, email):
                await self._chamar(
                    "github", "PUT", f"/github/times/{time}/membros/{email}", aceitos={200: "criado"}
                )
        return [acesso("github", time) for time in times]

    async def revogar_times_github(self, email: str, times: list[str]) -> None:
        for time in times:
            if await self._membro_do_time(time, email):
                await self._chamar(
                    "github", "DELETE", f"/github/times/{time}/membros/{email}", aceitos={204: "removido"}
                )

    # Chat: duplica, mas aceita Idempotency-Key

    async def _membro_do_canal(self, canal: str, email: str) -> bool:
        resposta = await self._chamar(
            "chat", "GET", f"/chat/canais/{canal}/membros", aceitos={200: "consultado"}
        )
        return any(registro["email"] == email for registro in resposta.json()["registros"])

    async def garantir_canais(self, email: str, canais: list[str]) -> list[dict[str, str]]:
        for canal in canais:
            if not await self._membro_do_canal(canal, email):
                await self._chamar(
                    "chat",
                    "POST",
                    f"/chat/canais/{canal}/membros",
                    json={"email": email},
                    headers={"Idempotency-Key": f"{self.pedido_id}:{canal}:{email}"},
                    aceitos={201: "criado", 200: "ja_existia"},
                )
        return [acesso("chat", canal) for canal in canais]

    async def revogar_canais(self, email: str, canais: list[str]) -> None:
        for canal in canais:
            if await self._membro_do_canal(canal, email):
                await self._chamar(
                    "chat", "DELETE", f"/chat/canais/{canal}/membros/{email}", aceitos={204: "removido"}
                )

    # Nuvem: duplica e não tem chave de idempotência

    async def _atribuicoes(self, email: str) -> list[dict[str, Any]]:
        resposta = await self._chamar(
            "nuvem", "GET", "/nuvem/papeis", params={"email": email}, aceitos={200: "consultado"}
        )
        return resposta.json()["atribuicoes"]

    async def garantir_papeis_nuvem(self, email: str, papeis: list[str]) -> list[dict[str, str]]:
        for papel in papeis:
            # Consulta antes de cada atribuição: é o único jeito de saber se uma
            # tentativa anterior gravou mesmo tendo respondido erro.
            if not any(a["papel"] == papel for a in await self._atribuicoes(email)):
                await self._chamar(
                    "nuvem",
                    "POST",
                    "/nuvem/papeis",
                    json={"email": email, "papel": papel},
                    aceitos={201: "criado"},
                )
        return [acesso("nuvem", papel) for papel in papeis]

    async def revogar_atribuicoes(self, email: str, ids: list[str]) -> None:
        atuais = {a["id"] for a in await self._atribuicoes(email)}
        for id_atribuicao in ids:
            if id_atribuicao in atuais:
                await self._chamar(
                    "nuvem",
                    "DELETE",
                    f"/nuvem/papeis/{id_atribuicao}",
                    aceitos={204: "removido", 404: "nao_encontrado"},
                )

    # Levantamento para o desligamento (só consultas)

    async def levantar_acessos(self, email: str, times: list[str], canais: list[str]) -> dict[str, Any]:
        """O que a pessoa tem hoje nos quatro sistemas, entre os alvos da política."""
        return {
            "email": email in await self._contas_email(),
            "times_github": [t for t in times if await self._membro_do_time(t, email)],
            "canais": [c for c in canais if await self._membro_do_canal(c, email)],
            "atribuicoes_nuvem": [
                {"id": a["id"], "papel": a["papel"]} for a in await self._atribuicoes(email)
            ],
        }
