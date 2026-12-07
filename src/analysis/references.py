"""Referência temporal e papéis de órgão e CNPJ resolvidos antes dos executores.

Separado de src/query_analysis.py em 2026-11-29 sem mudar a lógica; os nomes
continuam importáveis de lá.
"""

from __future__ import annotations

import re
from typing import Any

from src.analysis.entities import _normalize
from src.analysis.rules import _analisar, _analisar_com_trechos, _sem_trechos
from src.schema import QueryAnalysisResult, QueryFilters


def resolver_referencia_temporal(query: str, filtros: QueryFilters) -> QueryFilters:
    """Resolve uma única vez o default temporal de domínio antes dos executores.

    Referências explícitas sempre prevalecem. "Vigente" sem referência
    contratual explícita permanece separado; PCA usa seu ano próprio.
    """
    if not any(value is not None for value in (filtros.ano, filtros.ano_desde, filtros.ano_ate)):
        return filtros
    texto = _normalize(query)
    explicita = _analisar(query).referencia_temporal
    if explicita is not None:
        referencia = explicita
    elif re.search(r"\b(?:pca|plano\s+(?:anual\s+)?de\s+contratacoes)\b", texto):
        referencia = "pca"
    elif re.search(r"\b(?:vigentes?|vigencias?|em vigor)\b", texto):
        referencia = None  # Vigência de contratos/atas, distinta da assinatura.
    elif re.search(r"\b(?:contratos?|contratados?|assinados?)\b", texto):
        referencia = "assinatura"
    elif re.search(r"\b(?:contratacoes?|compras?|publicacoes?)\b", texto):
        referencia = "publicacao"
    else:
        # Não atribuir silenciosamente um ano sem contexto de domínio nem
        # conservar uma referência inventada pelo analisador LLM.
        referencia = None
    return filtros.model_copy(update={"referencia_temporal": referencia})


def _resolver_referencias_analise(resultado: QueryAnalysisResult) -> QueryAnalysisResult:
    """Materializa a referência resolvida no filtro legado e em cada intenção."""
    intencoes = [item.model_copy(update={
        "filtros": _resolver_papeis_entidade(
            item.pergunta, resolver_referencia_temporal(item.pergunta, item.filtros)),
    }) for item in resultado.intencoes]
    filtros = _resolver_papeis_entidade(
        resultado.query_original,
        resolver_referencia_temporal(resultado.query_original, resultado.filtros))
    if intencoes:
        filtros = intencoes[0].filtros
    return resultado.model_copy(update={"filtros": filtros, "intencoes": intencoes})


def _resolver_papeis_entidade(query: str, filtros: QueryFilters) -> QueryFilters:
    """Alinha papéis de órgão/unidade e CNPJ à menção explícita da pergunta."""
    atualizados: dict[str, Any] = {}
    if filtros.filtros_analiticos.get("cnpj"):
        atualizados["papel_cnpj"] = _analisar(query).papel_cnpj
    if filtros.orgao:
        atualizados["papel_orgao"] = _analisar(query).papel_orgao
    if not atualizados:
        return filtros
    return filtros.model_copy(update=atualizados)


def texto_sem_filtros(query: str) -> str:
    """Pergunta normalizada sem as expressões que viraram filtro de valor/ano.

    Para quem interpreta o resto da pergunta (ex.: ``structured_query``): em
    "média dos contratos com valor maior que 2000", "maior que 2000" já é o
    filtro, não um pedido de ranking, e "acima"/"milhão" não descrevem o objeto.
    """
    _, texto, trechos = _analisar_com_trechos(query)
    return _sem_trechos(texto, trechos)
