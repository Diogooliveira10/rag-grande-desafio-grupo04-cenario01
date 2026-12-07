"""Consultas SQL fixas sobre a base estruturada, como evidência para a geração.

Perguntas de ranking ("dez maiores contratações por valor"), estatística
("mediana", "valor médio", "quantas"), comparação ("pagaram mais do que"),
evolução ("ao longo de 2025") e agrupamento ("modalidades mais frequentes")
não se resolvem por busca semântica. Aqui a pergunta é classificada por regras
e respondida por uma consulta SQL **pré-escrita e parametrizada** (o LLM nunca
escreve SQL). O resultado vira ``Chunk`` com ``doc_type="sql"``, que
``src/pipeline.py`` põe à frente dos chunks da busca para o LLM citar.

Listagens explícitas de contratações também podem produzir uma evidência SQL
limitada aos termos do objeto, inclusive quando a pergunta exige cruzá-la com
evidência normativa.

Filtros vêm de ``query_analysis`` (ano, valor) e da própria pergunta (esfera
estadual/municipal, termos do objeto). O banco é o de ``src/structured_db.py``
(Postgres/Neon com ``DATABASE_URL``, senão SQLite local).

Desde 2026-12-07 este módulo é a fachada da etapa ``consulta_sql``: aqui ficam
``consultar_estruturado`` (a etapa, com o log), ``executar_consulta`` (as
tentativas de termos e o alerta de conferência), ``pode_consultar_sql_direto``
e os reexports. As partes moram em src/sql_query/: ``detection`` (que conta a
pergunta pede), ``execution`` (WHERE e um executor por tipo), ``clipping`` (o
recorte: valores resolvidos no banco, cabeçalho, condições da evidência),
``chunks`` (o resultado em chunks) e ``postgres`` (compilação para as tabelas
de fatos, sem I/O). Os testes trocam ``executar_consulta`` e
``DOCUMENTS_FILE`` aqui, onde ``consultar_estruturado`` os procura.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional

import config
from src import structured_db
from src.domain import purchase_status
from src.obs import Stage, default_logger
from src.schema import Chunk, Natureza, QueryFilters, QueryIntent
from src.structured_db import Banco
from src.sql_markdown import texto_markdown
from src.sensitivity import mascarar
from src.settings import Configuracao
from src.sql_query.detection import (  # noqa: F401  (reexportados)
    Consulta,
    LIMITE_RANKING,
    _COLUNA_DO_TIPO_DE_VALOR,
    _ESFERAS,
    _MESES,
    _MODALIDADES,
    _NUMEROS_POR_EXTENSO,
    _PALAVRAS_GENERICAS,
    _PALAVRAS_ORGAO_VAZIAS,
    _RADICAIS_GENERICOS,
    _RE_AGENTE,
    _RE_AGRUPAMENTO,
    _RE_CITACAO_DE_NORMA,
    _RE_CNPJ_COM_CONTA,
    _RE_COMPARACAO,
    _RE_CONTAGEM_CONTRATOS,
    _RE_CONTRATOS,
    _RE_ESTATISTICA,
    _RE_EVOLUCAO,
    _RE_LISTAGEM,
    _RE_LISTAGEM_CONTRATACOES,
    _RE_MES,
    _RE_NORMA_NUMERADA,
    _RE_NUMERO_CONTROLE_PNCP,
    _RE_N_RANKING,
    _RE_OBJETO_CONTRATACAO,
    _RE_PAGAMENTO,
    _RE_PCA,
    _RE_PEDIDO_ALEM_DA_LISTA,
    _RE_PEDIDO_DE_CNPJ,
    _RE_QUAIS_MODALIDADES,
    _RE_RANKING,
    _Recorte,
    _TIPO_CODIGO_INVALIDO,
    _agrupamento_da_pergunta,
    _campos_de_periodo,
    _consulta_de_um_registro,
    _esferas_da_pergunta,
    _limite_da_pergunta,
    _mes_da_pergunta,
    _minimo_por_grupo,
    _modalidade_e_objeto,
    _orgao_da_pergunta,
    _recorte_da_pergunta,
    _singular,
    _situacoes_da_pergunta,
    _tabela_da_pergunta,
    _termos_do_objeto,
    _termos_objeto_da_pergunta,
    _tipo_da_pergunta,
    consulta_da_intencao,
    detectar_consulta,
    requer_calculo,
)
from src.sql_query.execution import (  # noqa: F401  (reexportados)
    _Clausulas,
    _EXECUTORES,
    _EXPANSOES_DO_OBJETO,
    _Execucao,
    _MINIMO_VALORES_POR_ESFERA,
    _SEM_DUPLICATA,
    _SEM_DUPLICATA_MODALIDADE,
    _VALOR_MINIMO_INFORMADO,
    _brl,
    _clausula_de_situacao,
    _coluna_valor,
    _comparacao_esferas_insuficiente,
    _estatisticas,
    _executar,
    _executar_agrupamento,
    _executar_cnpj_fornecedor,
    _executar_contagem_tipada,
    _executar_estatistica,
    _executar_evolucao,
    _executar_identificador,
    _executar_lista,
    _filtro_de_cnpj,
    _filtro_de_objeto,
    _filtros_analiticos,
    _filtros_de_lista,
    _filtros_de_periodo,
    _filtros_de_registro,
    _filtros_de_valor_e_campos,
    _formatar_cnpj,
    _metricas_tabela,
    _n_registros,
    _resumir,
    _tabela_metricas,
    _tem_valor,
    _usa_modalidade,
    _where,
)
from src.sql_query.chunks import _POLITICA_LISTAGEM, _chunks  # noqa: F401  (reexportados)
from src.sql_query.clipping import (  # noqa: F401  (reexportados)
    _CAMPOS_NUMERICOS,
    _QUALIFICADORES_DE_ORGAO,
    _cabecalho,
    _completude,
    _descrever_termo,
    _orgao_casa,
    _palavras_casam,
    _preencher_recorte,
    _relaxamentos,
    _resolver_valores,
    _snapshot_do_banco,
    _vazio,
)
from src.sql_query.postgres import (  # noqa: F401  (reexportados)
    _DATASETS_SQL,
    _METRICAS_SQL,
    _condicoes_postgres,
    _sql_postgres,
    _validar_consulta_postgres,
    compilar_consulta_postgres,
)

DOCUMENTS_FILE = structured_db.DOCUMENTS_FILE


# --------------------------------------------------------------------------
# Execução (SQL com "?" como marcador; Banco.consultar adapta ao Postgres)
# --------------------------------------------------------------------------


# Situação da compra: regra de negócio, em src/domain/purchase_status.py.
_SITUACOES_INVALIDAS = purchase_status.SITUACOES_INVALIDAS


def executar_consulta(consulta: Consulta, banco: Banco, recorte: Optional[dict] = None,
                     *, markdown: Optional[list[str]] = None,
                     limiar_de_conferencia: Optional[float] = None) -> tuple[str, str, list[str]]:
    """Roda a consulta e devolve (sql, cabeçalho, linhas de resultado).

    Com ``recorte`` (dict vazio), preenche as condições da evidência —
    snapshot, denominador, correspondências, execução completa/parcial,
    filtros relaxados, completude por campo e tipo de resultado — para quem
    montar a resposta não precisar deduzir nada lendo o texto gerado.

    Termos do objeto são tentados todos com E. Se nada casa, ficam só os termos
    que casam com algum registro (com os demais filtros), de novo com E; se
    ainda nada, esses mesmos termos com OU ("ambulâncias e pavimentação" é a
    união dos dois assuntos). Termos que não casam com nada ficam de fora do
    OU, para uma palavra solta da pergunta não trazer registros de outro
    assunto. Se nenhum termo casa, o resultado diz que nenhuma contratação do
    corpus tem esse objeto, em vez de calcular sobre contratações de outro assunto.

    ``limiar_de_conferencia``: valor a partir do qual o resultado ganha o alerta
    de conferência na fonte; sem ele, o ``VALUE_REVIEW_THRESHOLD`` atual.
    """
    if limiar_de_conferencia is None:
        limiar_de_conferencia = config.atual().busca.value_review_threshold
    total = banco.consultar(f"SELECT COUNT(*) AS n FROM {consulta.tabela}")[0]["n"]
    consulta = _resolver_valores(consulta, banco)

    # A mesma tentativa é contada para decidir e de novo para o recorte: uma
    # consulta a cada vez (~0,08 s numa varredura da tabela).
    contagens: dict[tuple[tuple[str, ...], str], int] = {}

    def contagem(termos: tuple[str, ...], juncao: str = "AND") -> int:
        if (termos, juncao) not in contagens:
            where, parametros = _where(consulta, termos, juncao)
            contagens[(termos, juncao)] = banco.consultar(
                f"SELECT COUNT(*) AS n FROM {consulta.tabela}{where}", parametros)[0]["n"]
        return contagens[(termos, juncao)]

    tentativas = _tentativas_de_termos(consulta.termos_objeto, contagem)
    for indice, (termos, juncao) in enumerate(tentativas):
        if not termos or contagem(termos, juncao):
            tabelas: list[str] = []
            sql, linhas = _executar(banco, consulta, termos, juncao, markdown=tabelas if markdown is not None else None)
            alerta = _alerta_de_conferencia(banco, consulta, termos, juncao, limiar_de_conferencia)
            if alerta:
                linhas.append(alerta)
            if recorte is not None:
                _preencher_recorte(recorte, consulta, banco, total, contagem(termos, juncao),
                                   termos, juncao, relaxados=_relaxamentos(indice, consulta, termos, juncao))
            if markdown is not None and (recorte is None or recorte.get("registros_correspondentes")):
                tabelas.extend(texto_markdown(l) for l in linhas if l.startswith("Alerta de qualidade:"))
                markdown.extend(m for m in tabelas if m)
            return sql, _cabecalho(consulta, total, termos, juncao), linhas
    where, _ = _where(consulta, consulta.termos_objeto, "OR")
    if recorte is not None:
        # Nada casou, mesmo com os termos relaxados: é uma conclusão exaustiva
        # sobre o recorte, não uma falha de execução.
        _preencher_recorte(recorte, consulta, banco, total, 0,
                           consulta.termos_objeto, "OR", relaxados=_relaxamentos(len(tentativas), consulta, consulta.termos_objeto, "OR"))
    return (
        f"SELECT 1 FROM {consulta.tabela}{where}",
        _cabecalho(consulta, total, consulta.termos_objeto, "OR"),
        [f"Nenhum registro encontrado com os filtros aplicados e os termos de objeto: {', '.join(consulta.termos_objeto)}."],
    )


def _tentativas_de_termos(termos_objeto: tuple[str, ...],
                          contagem: Any) -> list[tuple[tuple[str, ...], str]]:
    """Combinações de termos a tentar, na ordem: todos com E; só os que casam
    com algum registro, com E; esses mesmos, com OU (``contagem(termos)`` diz
    quantos registros casam)."""
    tentativas = [(termos_objeto, "AND")]
    if len(termos_objeto) > 1:
        uteis = tuple(termo for termo in termos_objeto if contagem((termo,)))
        if uteis and uteis != termos_objeto:
            tentativas.append((uteis, "AND"))
        if len(uteis) > 1:
            tentativas.append((uteis, "OR"))
    return tentativas


def _alerta_de_conferencia(banco: Banco, consulta: Consulta, termos: tuple[str, ...], juncao: str,
                           limiar: float) -> Optional[str]:
    """Alerta quando o recorte tem valor igual ou acima do limiar de conferência.

    Contagem que também mostra o total (mostrar_total) recebe o alerta, porque
    o total exibido depende do valor fora do padrão; a comparação entre esferas
    também, pois a tabela dela traz total, média e máximo.
    """
    if not (consulta.tipo in {"ranking", "estatistica", "agrupamento", "evolucao"}
            and (consulta.metrica != "contagem" or consulta.mostrar_total or consulta.comparacao_esferas)):
        return None
    where, params = _where(consulta, termos, juncao)
    coluna = _coluna_valor(consulta)
    extremo = banco.consultar(
        f"SELECT MAX({coluna}) AS maior FROM {consulta.tabela}{where}", params,
    )[0]["maior"]
    if extremo is None or float(extremo) < limiar:
        return None
    return (f"Alerta de qualidade: o recorte contém valor registrado de {_brl(extremo)}, "
            "igual ou acima do limiar de conferência. Confirme na fonte PNCP antes de interpretar "
            "totais ou rankings; os valores foram preservados, sem correção ou exclusão.")


def pode_consultar_sql_direto(
    query: str, filtros: QueryFilters, bases: Iterable[Natureza],
    *, intencao: Optional[QueryIntent] = None,
) -> bool:
    """Planejamento sem I/O; só contas que podem dispensar a busca vetorial."""
    bases = list(bases)
    if not bases or not set(bases) <= {Natureza.ESTRUTURADA, Natureza.AGREGADA}:
        return False
    consulta = consulta_da_intencao(intencao) if intencao is not None else detectar_consulta(query, filtros, bases)
    return bool(consulta and (consulta.tipo in {"estatistica", "ranking", "agrupamento", "evolucao", "cnpj_fornecedor"}
                              or consulta.listagem_direta)
                and not consulta.norma_citada)


# Linhas do resultado SQL gravadas no log da etapa ``consulta_sql``.
_LINHAS_NO_LOG = 20


def consultar_estruturado(
    query: str,
    filtros: QueryFilters,
    bases: Iterable[Natureza],
    *,
    run_id: str = "sem-run-id",
    query_id: str = "sem-query-id",
    banco: Optional[Banco] = None,
    documents_file: Optional[Path] = None,
    intencao: Optional[QueryIntent] = None,
    configuracao: Optional[Configuracao] = None,
) -> list[Chunk]:
    """Etapa ``consulta_sql``: devolve chunks com o resultado, ou ``[]``.

    Sem pergunta de conta, ou sem ``documents.jsonl`` na máquina, não roda nem
    registra nada. Erro na consulta (ex.: Neon fora do ar) é registrado no log
    e não derruba o pipeline: a resposta segue só com a busca normal.
    ``configuracao`` dá o limiar de conferência de valor e o tamanho dos
    trechos; sem ela, valem os atuais.
    """
    limiar = configuracao.busca.value_review_threshold if configuracao is not None else None
    chunk_chars = configuracao.llm.generation_chunk_chars if configuracao is not None else None
    consulta = consulta_da_intencao(intencao) if intencao is not None else detectar_consulta(query, filtros, bases)
    documents_file = Path(documents_file or DOCUMENTS_FILE)
    if consulta is None or not documents_file.exists():
        from src.obs import registrar_pulo
        registrar_pulo(run_id=run_id, query_id=query_id, stage=Stage.CONSULTA_SQL, query=query,
                       motivo="nao_aplicavel" if consulta is None else "corpus_ausente")
        return []
    banco = banco or structured_db.banco_padrao()
    try:
        with default_logger.span(
            run_id=run_id,
            query_id=query_id,
            stage=Stage.CONSULTA_SQL,
            input=query,
            extra={"tabela": consulta.tabela, "tipo": consulta.tipo, "banco": banco.rotulo_publico()},
        ) as span:
            structured_db.validar_banco(documents_file, banco)
            with structured_db.observar_consultas() as consultas:
                span.extra["execucao_sql"] = consultas
                recorte: dict[str, Any] = {}
                with banco.sessao():
                    tabelas: list[str] = []
                    sql, cabecalho, linhas = executar_consulta(consulta, banco, recorte, markdown=tabelas,
                                                               limiar_de_conferencia=limiar)
                _marcar_valor_unitario_indisponivel(recorte, filtros, intencao)
            markdown = "\n\n".join(tabelas)
            chunks = _chunks(consulta, sql, cabecalho, linhas, banco, recorte, markdown=markdown,
                             chunk_chars=chunk_chars)
            _registrar_no_log(span, sql, cabecalho, linhas, markdown, chunks, recorte)
            return chunks
    except Exception:
        return []


def _marcar_valor_unitario_indisponivel(recorte: dict[str, Any], filtros: QueryFilters,
                                        intencao: Optional[QueryIntent]) -> None:
    """Pedido de preço por unidade: o dado não existe e o valor total não o substitui."""
    if filtros.tipo_valor == "unitario" or (intencao is not None and intencao.filtros.tipo_valor == "unitario"):
        recorte.update({
            "calculo_disponivel": False,
            "tipo_resultado": "calculo_indisponivel",
            "valor_unitario_indisponivel": True,
            "calculo_motivo": (
                "o preço por unidade não está disponível nos dados; "
                "o valor total do contrato não pode substituí-lo"
            ),
        })


def _registrar_no_log(span: Any, sql: str, cabecalho: str, linhas: list[str], markdown: str,
                      chunks: list[Chunk], recorte: dict[str, Any]) -> None:
    """O que a etapa ``consulta_sql`` deixa no log para acompanhar o dado até a resposta."""
    span.extra.update({
        "sql": sql, "linhas": len(linhas), "chunks": len(chunks),
        # O que a consulta devolveu, para acompanhar o dado até a resposta.
        "cabecalho": cabecalho,
        "resultado": linhas[:_LINHAS_NO_LOG],
        # Markdown completo, além do resumo textual legado. Nenhuma
        # linha da tabela é removida pelo limite _LINHAS_NO_LOG.
        "resultado_markdown": mascarar(markdown)[0],
        "linhas_fora_do_log": max(0, len(linhas) - _LINHAS_NO_LOG),
        "chunk_ids": [chunk.metadata.chunk_id for chunk in chunks],
        # Confiabilidade no recorte, completude e cobertura separadas:
        # não se deduz isso lendo o texto da resposta.
        "recorte": recorte,
    })
    from src.log_evidence import auditoria_completa
    if auditoria_completa():
        span.extra["auditoria_evidencias"] = {
            "modo": "completo", "cabecalho": cabecalho,
            "resultado_completo": linhas, "chunk_ids": [c.metadata.chunk_id for c in chunks],
        }
    span.set_result(f"{len(linhas)} linha(s) em {len(chunks)} chunk(s)")


__all__ = ["Consulta", "consultar_estruturado", "detectar_consulta", "executar_consulta"]
