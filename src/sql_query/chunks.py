"""O resultado da consulta SQL em chunks de evidência para a geração.

``_chunks`` divide as linhas do resultado em partes que cabem no tamanho do
trecho, repete o cabeçalho em cada uma e anota nos metadados o SQL, o recorte,
a política de leitura dos valores e se a resposta pode ser montada sem o LLM
(``geracao_deterministica``).

Separado de src/structured_query.py em 2026-12-07 sem mudar a lógica; os
nomes continuam importáveis de lá.
"""

from __future__ import annotations

import hashlib
from typing import Any, Optional

import config
from src import structured_db
from src.schema import Chunk, ChunkMetadata, Natureza
from src.sql_query.detection import Consulta
from src.structured_db import Banco


_POLITICA_LISTAGEM = ("Campo sem valor aparece como \"não informado\"; valor de R$ 0,00 é o que "
                      "o registro traz, não um campo ausente. Esta amostra não é um censo do RJ.")


def _chunks(consulta: Consulta, sql: str, cabecalho: str, linhas: list[str], banco: Banco,
            recorte: Optional[dict[str, Any]] = None, *, markdown: str = "",
            chunk_chars: Optional[int] = None) -> list[Chunk]:
    """Resultado em um ou mais chunks que cabem em ``chunk_chars`` (sem ele, o
    ``GENERATION_CHUNK_CHARS`` atual; a geração corta o que passar disso); o
    cabeçalho se repete em cada parte."""
    if chunk_chars is None:
        chunk_chars = config.atual().llm.generation_chunk_chars
    limite = max(300, chunk_chars - 40)
    partes: list[list[str]] = [[]]
    for linha in linhas or ["(nenhum registro)"]:
        cabeca = len(cabecalho) if len(partes) == 1 else 70
        tamanho = cabeca + sum(len(l) + 1 for l in partes[-1]) + len(linha) + 1
        if tamanho > limite and (partes[-1] or len(partes) == 1):
            partes.append([])
        partes[-1].append(linha)
    sem_registros = bool(recorte and recorte.get("tipo_resultado") == "sem_correspondencia") or not linhas or all(
        linha.strip().casefold() == "(nenhum registro)"
        or linha.strip().casefold().startswith("nenhum registro encontrado")
        for linha in linhas)
    assinatura = hashlib.sha256(f"{sql}|{consulta}".encode("utf-8")).hexdigest()[:12]
    base_id = structured_db.BASE_PCA if consulta.tabela == "pca_planos" else structured_db.BASE_CONTRATACOES
    natureza = Natureza.AGREGADA if consulta.tabela == "pca_planos" else Natureza.ESTRUTURADA
    return [
        Chunk(
            content=(cabecalho if indice == 1 else f"(continuação da consulta SQL acima, parte {indice}; mesmos filtros)")
            + "\n"
            + "\n".join(parte),
            metadata=ChunkMetadata(
                source_file=banco.rotulo_publico(),
                chunk_id=f"sql:{consulta.tabela}:{consulta.tipo}:{assinatura}:{indice}",
                base_id=base_id,
                doc_type="sql",
                natureza=natureza,
                chunking_strategy="consulta_sql",
                extras={"sql": sql, "tipo": consulta.tipo, "parte": indice, "partes": len(partes),
                        "resultado_sql": {"cabecalho": cabecalho, "linhas": parte,
                            # A primeira evidência também contém a apresentação
                            # integral da consulta, não limitada ao prompt.
                            "markdown": markdown if indice == 1 else "",
                            "metrica": consulta.metrica, "tipo": consulta.tipo,
                            "comparacao_esferas": consulta.comparacao_esferas,
                            "politica": _POLITICA_LISTAGEM if consulta.tipo == "listagem" else
                            "Totais somam os valores registrados, inclusive zeros/centavos; "
                            "média, mediana, mínimo e máximo consideram valores >= R$ 1,00. "
                            "Campos ausentes não são zero. Esta amostra não é um censo do RJ.",
                            "recorte": recorte},
                        "calculo_disponivel": (
                            False if recorte and recorte.get("tipo_resultado") == "calculo_indisponivel"
                            else None
                        ),
                        "valor_unitario_indisponivel": bool(
                            recorte and recorte.get("valor_unitario_indisponivel")
                        ),
                        # Listagem vazia não dispensa a busca: o objeto pode
                        # estar com outra palavra ("UTI móvel"), e a busca
                        # semântica ainda acha; o LLM recebe o zero e os trechos.
                        "geracao_deterministica": (consulta.tipo in {"estatistica", "ranking", "agrupamento", "evolucao"}
                                                   or (consulta.tipo == "cnpj_fornecedor" and not sem_registros)
                                                   or (consulta.listagem_direta and not sem_registros)
                                                   or (recorte and recorte.get("valor_unitario_indisponivel")
                                                       and not sem_registros))
                        and not consulta.norma_citada,
                        # Nada atendeu aos filtros: é ausência na amostra, não um número calculado.
                        "sem_registros": sem_registros},
            ),
        )
        for indice, parte in enumerate(partes, 1)
    ]
