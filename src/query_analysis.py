"""Etapa query_analysis: extrai da pergunta filtros de valor, período e órgão.

Determinística (regex e regras, sem LLM) e **conservadora**: um filtro só é
criado quando a leitura não deixa dúvida. Na dúvida, nenhum filtro: filtro
faltando deixa a resposta mais ampla; filtro errado dá resposta errada, porque
``structured_query`` aplica ano e valor como WHERE estrito.

Regras principais:

- **Valor** só depois de um gatilho de comparação ("acima de", "superior a",
  "maior que", "no máximo"...), com o número logo em seguida e um final limpo
  (fim da frase, pontuação, "em 2025", "e", verbo). Número seguido de
  substantivo, "%", "/", "(" ou "de <palavra>" é contagem, data ou
  percentual. Número pequeno (< 1.000) sem sinal de dinheiro (R$, reais, mil,
  milhão, mi, bi, k, centavos) também não vira valor: "mais de 3 por
  modalidade" é contagem. Gatilho depois de atributo que não é dinheiro
  ("quantidade superior a", "prazo de até") ou de tempo ("ano maior que")
  não gera valor.
- **Ano** só com contexto de ano. Número usado como valor, número de norma ou
  processo ("Lei 14.133/2021", "Lei nº 14.133, de 1º de abril de 2021",
  "pregão 05/2023") e número de contagem ("2000 cestas", "mais de 2000
  itens") não são ano. Dois ou mais anos diferentes viram período do menor ao
  maior ("2024 x 2025", "entre 2024 e 2025", "2023, 2024 e 2025"). "A partir
  de", "desde", "depois de", "até", "antes de" dão períodos abertos, com dia,
  mês, semestre, início ou fim se houver. Período aberto que contradiz o ano
  da pergunta vira nenhum filtro de ano.

As partes moram em src/analysis/ desde 2026-11-29: ``rules`` (análise por
regras), ``llm_analysis`` (modo llm, prompt e cache), ``references``
(referência temporal e papéis) e ``retrieval_filters`` (filtros para a
busca). Aqui ficam ``analisar_query`` (a etapa, com o log) e os reexports.
Ao trocar um nome num teste, troque-o onde mora a função que o usa:
``ANALYSIS_MODE`` e ``default_logger`` aqui; ``ANALYSIS_CACHE`` e
``PROMPT_VERSION`` em ``src.analysis.llm_analysis``; ``ORGAOS_CORPUS_PATH`` em
``src.analysis.catalog``; ``_palavras_dos_objetos`` em
``src.analysis.supplier_names``.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import config
from src.obs import Stage, default_logger
from src.settings import ConfiguracaoLlm
from src.schema import QueryAnalysisResult, QueryFilters, QueryIntent
from src.analysis.catalog import ORGAOS_CORPUS_PATH  # noqa: F401  (reexportado; troque em catalog)
from src.analysis.supplier_names import _palavras_dos_objetos  # noqa: F401  (idem, em supplier_names)
from src.analysis.entities import (  # noqa: F401  (reexportados)
    _APELIDOS_DE_FORNECEDOR,
    _APELIDOS_SO_COM_MAIUSCULA,
    _ARTIGOS_ANTES_DE_NOME,
    _CNPJ_RE,
    _COMECOS_DE_NOME_COMPOSTO,
    _CONTINUA_SEM_CATALOGO,
    _Catalogo,
    _ESCOPO_ESTADUAL,
    _FIM_DO_NOME_DO_ORGAO,
    _GATILHOS_DE_FORNECEDOR,
    _GATILHOS_FORTES,
    _GATILHOS_ORGAO,
    _GATILHO_EXIGE,
    _GENERICAS_DE_FORNECEDOR,
    _INTRODUTORES_DE_NOME,
    _LeitorDeOrgao,
    _MARCADOR_DE_CIDADE,
    _MUNICIPIOS_RJ,
    _NAO_E_ORGAO,
    _NAO_SAO_NOME,
    _NOME_DUPLICADO_ESTADO_CIDADE,
    _PALAVRAS_FUNCIONAIS,
    _PALAVRA_CONECTORA,
    _PARCELA_MINIMA_DO_PROPRIO_FORNECEDOR,
    _PONTUACAO,
    _QUALIFICADORES_DE_ORGAO,
    _SIGLAS_DE_ORGAO,
    _SIGLA_NO_NOME_RE,
    _SINONIMOS_DE_ORGAO,
    _TOKEN_DE_NOME_RE,
    _VAZIAS_DE_NOME,
    _VERBOS_COMUNS_DEPOIS_DO_NOME,
    _catalogo_de_orgaos,
    _em_escopo_estadual,
    _estender_para_tras,
    _extrair_cnpjs,
    _extrair_fornecedor,
    _extrair_municipio,
    _extrair_orgao,
    _municipio_em,
    _nome_a_partir_do_gatilho,
    _nome_curto_de_fornecedor,
    _nome_sem_catalogo,
    _normalize,
    _orgao_do_catalogo,
    _orgao_do_municipio,
    _sem_marcador_de_cidade,
    _sem_pista_de_maiuscula,
    _sigla_de_orgao,
    _token_casa,
    _tokens_de_nome,
    _valor_do_catalogo,
    gerar_catalogo_de_orgaos,
)
# Leitura de valores e períodos: regras puras, em src/domain/values_and_periods.py.
from src.domain.values_and_periods import (  # noqa: F401  (reexportados)
    Span,
    _ABERTO_RE,
    _ANO,
    _ANO_SOLTO_RE,
    _ANTES,
    _ATE,
    _ATRIBUTO_DE_TEMPO_ANTES_RE,
    _ATRIBUTO_NAO_MONETARIO_ANTES_RE,
    _Aberto,
    _COMPARACAO_DE_ANO_RE,
    _COMPLEMENTO_RE,
    _CONTAGEM_ADIANTE_RE,
    _CONTEXTO_DE_VALOR_RE,
    _CONTEXTO_FORTE_DE_ANO_RE,
    _CONTEXTO_MUITO_FORTE_DE_ANO_RE,
    _DATA,
    _DATA_SOLTA_RE,
    _DEPOIS,
    _DESDE,
    _DE_DE_TEMPO_RE,
    _DINHEIRO_RE,
    _EM_DIANTE_RE,
    _EXPRESSAO_DE_TEMPO_ANTES_RE,
    _EXPRESSAO_DE_TEMPO_DEPOIS_RE,
    _FAIXA_AMBIGUA_RE,
    _FAIXA_DE_A_RE,
    _FAIXA_ENTRE_RE,
    _GATILHOS_DE_TEMPO,
    _GATILHOS_MAXIMO,
    _GATILHOS_MINIMO,
    _GATILHO_DE_GRANDEZA_ANTES_RE,
    _GATILHO_MAXIMO_RE,
    _GATILHO_MINIMO_RE,
    _GRUPOS_DE_ANO,
    _LADO_DE_PERIODO,
    _MES,
    _MESES,
    _MES_NUM,
    _MOEDA_DEPOIS_RE,
    _MULTIPLICADORES,
    _NAO_SAO_QUANTIDADE,
    _NOME_DE_EMPRESA_ANTES_RE,
    _NOME_DE_EMPRESA_DEPOIS,
    _OU_ANTES_RE,
    _PALAVRAS_NEUTRAS,
    _PALAVRA_DE_DINHEIRO,
    _PAR_DE_ANOS_RE,
    _PERIODO_DE_DOIS_ANOS_RE,
    _PERIODO_RE,
    _Periodo,
    _QUALIFICADOR_DE_VIGENCIA_RE,
    _SUBSTANTIVOS_DE_CONTAGEM,
    _TEM_CARA_DE_ANO_RE,
    _VALOR_ANTES_RE,
    _Valor,
    _Valores,
    _ano_simples_depois_de_gatilho_e_contagem,
    _anos_soltos,
    _contagem_adiante,
    _eh_ano,
    _extrair_periodo,
    _extrair_valores,
    _faixa,
    _final_limpo,
    _ler_dinheiro,
    _limite_por_gatilho,
    _parse_numero,
    _periodo_aberto,
    _sem_percentual_data_ou_letra_colada,
    _sobrepoe,
    _unidade_de_tempo,
)
from src.sensitivity import mascarar
# As partes da etapa, reexportadas: quem importa daqui não muda.
from src.analysis import llm_analysis  # noqa: F401  (ANALYSIS_CACHE e PROMPT_VERSION moram lá)
from src.analysis.llm_analysis import (  # noqa: F401  (reexportados)
    _PROMPT,
    _analisar_llm,
    _analise_do_cache,
    _analysis_key,
    _chamar_llm_de_analise,
    _gravar_cache,
    _intencao_validada,
    _schema_analise,
    arquivo_do_cache,
)
from src.analysis.rules import (  # noqa: F401  (reexportados)
    _ESFERAS,
    _LEI_POR_NOME_RE,
    _MODALIDADES,
    _NAO_SAO_ORGAO,
    _NORMA_COM_ESFERA_RE,
    _NORMA_RE,
    _NORMA_SEM_NUMERO_RE,
    _PERGUNTA_COM_CONTA_RE,
    _PERGUNTA_SOBRE_CONTRATOS_RE,
    _PLANO_COM_ANO_RE,
    _PROCESSO_RE,
    _REGISTRO_COM_VIGENCIA_RE,
    _SENTIDO_COMUM_DE_MODALIDADE_RE,
    _TIPO_NORMA,
    _VIGENCIA_RE,
    _agrupamentos_da_pergunta,
    _analisar,
    _analisar_com_trechos,
    _entidades_da_pergunta,
    _esfera_da_pergunta,
    _metrica_da_pergunta,
    _modalidade_da_pergunta,
    _papel_cnpj,
    _papel_orgao,
    _referencia_da_pergunta,
    _sem_trechos,
    _tipo_de_valor_da_pergunta,
    _trechos_bloqueados,
)
from src.analysis.references import (  # noqa: F401  (reexportados)
    _resolver_papeis_entidade,
    _resolver_referencias_analise,
    resolver_referencia_temporal,
    texto_sem_filtros,
)
from src.analysis.retrieval_filters import _marcar_obrigatorio, filtros_para_retrieve  # noqa: F401


ANALYSIS_MODE = os.getenv("QUERY_ANALYSIS_MODE", "regras")


# Tamanho máximo de cada texto da saída gravada no log: no modo llm, as
# subperguntas repetem trechos da pergunta.
_LIMITE_DE_TEXTO_NO_LOG = 500


def _para_o_log(valor: Any) -> Any:
    """Saída da etapa como vai para o log: sem ``query_original`` (já é o input),
    com CPF, telefone e e-mail pessoal mascarados e textos longos cortados.

    ``obs.py`` só mascara input/output que são texto, e a saída desta etapa é
    um dicionário (no modo llm, com a pergunta repetida nas subperguntas).
    """
    if isinstance(valor, dict):
        return {chave: _para_o_log(item) for chave, item in valor.items() if chave != "query_original"}
    if isinstance(valor, list):
        return [_para_o_log(item) for item in valor]
    if isinstance(valor, str):
        texto = mascarar(valor)[0]
        return texto if len(texto) <= _LIMITE_DE_TEXTO_NO_LOG else texto[:_LIMITE_DE_TEXTO_NO_LOG] + "…"
    return valor


def analisar_query(
    query: str,
    *,
    run_id: str = "sem-run-id",
    query_id: str = "sem-query-id",
    cliente: Any = None,
    modo: Optional[str] = None,
    configuracao: Optional[ConfiguracaoLlm] = None,
) -> QueryAnalysisResult:
    """Etapa query_analysis: extrai ano/valor/órgão mencionados na pergunta.

    Não filtra nada sozinha — devolve QueryAnalysisResult para quem orquestra
    (pipeline.py) decidir o que fazer com os filtros (ver `filtros_para_retrieve`).
    ``configuracao`` vale para o modo LLM (provedor e chave do cache); sem ela, a atual.
    """
    with default_logger.span(
        run_id=run_id, query_id=query_id, stage=Stage.QUERY_ANALYSIS, input=query
    ) as span:
        if (modo or ANALYSIS_MODE) == "llm" and isinstance(query, str) and query.strip():
            try:
                result = _resolver_referencias_analise(_analisar_llm(query, cliente, span, configuracao))
                span.set_result(_para_o_log(result.model_dump(mode="json")))
                return result
            except Exception as error:
                # A mensagem de erro de validação repete o texto que o LLM devolveu.
                span.status = "degradado"
                span.extra["error_type"] = type(error).__name__
                span.extra["fallback"] = _para_o_log(f"{type(error).__name__}: {error}")
                if cliente is None and isinstance(error, (ValueError, KeyError)):
                    result = _resolver_referencias_analise(
                        QueryAnalysisResult(query_original=query, filtros=_analisar(query)))
                    _gravar_cache(query, result, span.extra.get("llm", {}), span.extra["fallback"],
                                  configuracao)
        result = _resolver_referencias_analise(
            QueryAnalysisResult(query_original=query, filtros=_analisar(query)))
        span.set_result(_para_o_log(result.filtros.model_dump(exclude_none=True)))
        return result


__all__ = ["analisar_query", "filtros_para_retrieve", "texto_sem_filtros"]


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["orgaos"]:
        gerado = gerar_catalogo_de_orgaos()
        print(f"{len(gerado['nomes'])} nomes e {len(gerado['siglas'])} siglas em {ORGAOS_CORPUS_PATH}")
    else:
        print("uso: py -m src.query_analysis orgaos   (regenera data/config/orgaos_corpus.json)")
