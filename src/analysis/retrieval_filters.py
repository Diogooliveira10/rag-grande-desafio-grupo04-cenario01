"""Filtros da análise traduzidos para o formato que a busca lê (``src/retrieval/filters.py``).

Separado de src/query_analysis.py em 2026-11-29 sem mudar a lógica; os nomes
continuam importáveis de lá.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from src.schema import QueryFilters


def filtros_para_retrieve(filtros: QueryFilters) -> dict[str, Any]:
    """Converte QueryFilters no dict de filtros que src.retrieve._matches_filters lê.

    "orgao" e "valor" vivem em ChunkMetadata.extras; "data_vigencia" é campo
    de primeira classe. Faixas (valor entre X e Y; ano => intervalo de datas)
    usam o formato de lista de condições — depende da extensão de
    _matches_filters que aceita múltiplas condições AND por chave (ver
    retrieve.py). Sem essa extensão, apenas o limite inferior seria aplicado.
    """
    resultado: dict[str, Any] = {}
    if filtros.orgao:
        chave_orgao = "unidade_nome" if filtros.papel_orgao == "unidade" else "orgao"
        resultado[chave_orgao] = {"operator": "contains", "value": filtros.orgao}
    if filtros.valor_min is not None and filtros.valor_max is not None:
        resultado["valor"] = [
            {"operator": ">" if filtros.valor_min_exclusivo else ">=", "value": filtros.valor_min},
            {"operator": "<" if filtros.valor_max_exclusivo else "<=", "value": filtros.valor_max},
        ]
    elif filtros.valor_min is not None:
        resultado["valor"] = {"operator": ">" if filtros.valor_min_exclusivo else ">=", "value": filtros.valor_min}
    elif filtros.valor_max is not None:
        resultado["valor"] = {"operator": "<" if filtros.valor_max_exclusivo else "<=", "value": filtros.valor_max}
    # O ano filtra a referência temporal já resolvida pelo plano semântico.
    # ``None`` aqui mantém compatibilidade com QueryFilters construído à mão;
    # perguntas analisadas resolvem contrato/compra/PCA antes desta tradução.
    primeiro_ano, ultimo_ano = filtros.intervalo_de_anos()
    if filtros.referencia_temporal == "pca":
        anos = []
        if primeiro_ano is not None:
            anos.append({"operator": ">=", "value": primeiro_ano})
        if ultimo_ano is not None:
            anos.append({"operator": "<=", "value": ultimo_ano})
        if anos:
            resultado["ano_pca"] = anos
    elif filtros.referencia_temporal == "vigencia":
        # Norma vigente no período = começou a valer antes do fim dele. O
        # início da vigência vem de src/corpus_quality.py (só a base
        # normativa tem o campo). Nenhuma norma do corpus foi revogada; quando
        # houver, entra também data_vigencia_fim >= início do período.
        if ultimo_ano is not None:
            resultado["data_vigencia_inicio"] = {"operator": "<", "value": date(ultimo_ano + 1, 1, 1)}
    else:
        campo = {
            "assinatura": "data_assinatura", "resultado": "data_resultado",
            "publicacao": "data_publicacao",
        }.get(filtros.referencia_temporal, "data_vigencia")
        datas = []
        if primeiro_ano is not None:
            datas.append({"operator": ">=", "value": date(primeiro_ano, 1, 1)})
        if ultimo_ano is not None:
            datas.append({"operator": "<", "value": date(ultimo_ano + 1, 1, 1)})
        if datas:
            resultado[campo] = datas
    for campo in ("esfera", "municipio", "uf", "fornecedor"):

        if filtros.filtros_analiticos.get(campo) is not None:
            resultado[campo] = {"operator": "==", "value": filtros.filtros_analiticos[campo]}
    if filtros.filtros_analiticos.get("cnpj"):
        chave_cnpj = f"{filtros.papel_cnpj}_cnpj" if filtros.papel_cnpj else "cnpj"
        resultado[chave_cnpj] = {"operator": "contains", "value": filtros.filtros_analiticos["cnpj"]}
    if filtros.filtros_analiticos.get("modalidade"):
        # No PNCP a modalidade vem como "Pregão - Eletrônico": contém cada palavra.
        resultado["modalidade"] = [
            {"operator": "contains", "value": palavra}
            for palavra in filtros.filtros_analiticos["modalidade"].split()
        ]
    # O recorte explícito é obrigatório na natureza à qual se aplica. A busca
    # distingue inaplicabilidade (ex.: valor contratual em norma) de falta do
    # campo em um registro estruturado; esta última não autoriza relaxamento.
    return {chave: _marcar_obrigatorio(condicao) for chave, condicao in resultado.items()}


def _marcar_obrigatorio(condicao: Any) -> Any:
    if isinstance(condicao, list):
        return [{**item, "optional": False} for item in condicao]
    return {**condicao, "optional": False}
