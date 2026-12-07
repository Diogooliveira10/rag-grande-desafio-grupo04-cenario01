"""Análise da pergunta pelo LLM (modo ``llm``): prompt, cache e validação das intenções.

Separado de src/query_analysis.py em 2026-11-29 sem mudar a lógica. Os nomes
continuam importáveis de lá, menos o estado que só este módulo lê:
``ANALYSIS_CACHE`` e ``PROMPT_VERSION`` moram só aqui (quem os troca num teste
troca neste módulo).
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from pathlib import Path
from typing import Any, Optional

import config
from src.analysis.entities import _catalogo_de_orgaos, _normalize
from src.analysis.rules import _analisar
from src.schema import QueryAnalysisResult, QueryIntent
from src.settings import ConfiguracaoLlm

# Cache da análise pelo LLM. Vazio = o arquivo da configuração atual
# (ANALYSIS_CACHE_FILE), lido a cada uso; um valor aqui (testes) o fixa.
ANALYSIS_CACHE: Path | None = None


def arquivo_do_cache() -> Path:
    """O cache fixado em ``ANALYSIS_CACHE`` ou, sem ele, o da configuração atual."""
    return ANALYSIS_CACHE if ANALYSIS_CACHE is not None else config.atual().caminhos.analysis_cache_file


PROMPT_VERSION = "intencoes-v7-semantic-entity-roles"
_PROMPT = """Analise necessidades de evidência de uma pergunta sobre contratações públicas do RJ.
Não responda à pergunta e não escreva SQL. Retorne JSON {\"intencoes\":[...]} com até 4 intenções.
Cada intenção: pergunta (subpergunta fiel), bases, filtros, operacao, termos_objeto, limite.
bases permitidas: normativa, estruturada, agregada, conversacional. Escolha evidência necessária,
não todas as bases sugeridas pelas palavras: norma/requisito -> normativa; registro/lista/ranking
de contratos -> estruturada; preço por item/estatística por modalidade -> agregada e estruturada;
relato/ata -> conversacional. Comparação técnica exige também normativa. Pergunta composta exige
intenções separadas, por exemplo regras de participação e oportunidades abertas.
operacao: buscar, ranking, estatistica, agrupamento, evolucao. termos_objeto: palavras do objeto,
sem órgão, ano ou valor. Não invente sinônimos técnicos nem equivalência entre produtos.
filtros opcionais: ano, ano_final, valor_min, valor_max, valor_min_exclusivo, valor_max_exclusivo,
orgao (somente um nome específico, não 'órgãos estaduais'), papel_orgao (orgao,unidade), filtros_analiticos,
metrica (contagem,soma,media,mediana,minimo,maximo), agrupamentos, referencia_temporal,
tipo_valor (contratado,estimado,homologado), tipo_medida (global,unitaria), granularidade (contrato,item,pca), papel_cnpj (orgao,fornecedor), minimo_por_grupo.
Campos analíticos: esfera,municipio,uf,modalidade,fornecedor,orgao_nome,unidade_nome,categoria,
classe,mes_assinatura,mes_publicacao. esfera use estadual,municipal,federal; uf use RJ.
referencia_temporal: assinatura para contrato firmado/assinado ou valor contratado;
publicacao para compra publicada; resultado para homologação; pca para plano;
vigencia para normas; propostas para oportunidades abertas. Ano de número de lei não é filtro.
Use limites numéricos explícitos: acima de é exclusivo, a partir de é inclusivo.
Maior total por fornecedor é agrupamento com soma, não ranking de contratos individuais.
Uma média/mediana por unidade exige tipo_medida=unitaria e granularidade=item; mantenha tipo_valor=homologado quando pedido. Não use valor global como unitário.
Exemplo de formato: {"intencoes":[{"pergunta":"Liste contratos", "bases":["estruturada"],
"filtros":{"ano":2025,"filtros_analiticos":{"uf":"RJ","esfera":"estadual"}},
"operacao":"buscar","termos_objeto":[],"limite":10}]}.
uf, esfera, município e modalidade ficam SOMENTE em filtros.filtros_analiticos.
termos_objeto fica na intenção, FORA de filtros. limite é entre 1 e 50, nunca 100.
Não inclua agrupamento quando a pergunta apenas pede um campo junto de uma lista.
Estar no RJ não implica esfera estadual: não filtre esfera se a pergunta não a especificou.
Toda operação de total/média/mediana/contagem exige operacao analítica, não buscar.
Frequência/mais usada exige agrupamento e contagem, com recorte comprovável.
Referências como 'nessas contratações' sem contexto anterior não identificam um conjunto:
não invente objeto, órgão ou ano para completar a referência.
Em perguntas sobre PCA, Secretaria citada sem papel explícito é a unidade responsável;
se a pergunta disser explicitamente órgão, use o órgão. Não invente nomes de órgão/unidade.
Não filtre esfera ao comparar estadual com municipal. Não transforme contagem mínima de contratos
em valor monetário. Campos ausentes ficam ausentes. Não acrescente campos fora deste contrato."""


def _analysis_key(query: str, configuracao: Optional[ConfiguracaoLlm] = None) -> str:
    llm = configuracao or config.atual().llm
    inventory = config.ROOT_DIR / "data" / "inventory" / "v6.json"
    version = hashlib.sha256(inventory.read_bytes()).hexdigest() if inventory.exists() else "sem-inventario"
    catalogo = _catalogo_de_orgaos()
    assinatura_catalogo = catalogo.assinatura if catalogo else "sem-catalogo"
    return hashlib.sha256(json.dumps([query, llm.generation_model, PROMPT_VERSION, _PROMPT, version,
        assinatura_catalogo,
        date.today().isoformat(), llm.openrouter_model_fallback, bool(llm.openrouter_api_key),
        llm.provider_mode, llm.ollama_url, llm.openrouter_base_url,
        llm.openrouter_max_tokens], ensure_ascii=False).encode()).hexdigest()


def _gravar_cache(query: str, result: QueryAnalysisResult, llm: dict, fallback: Optional[str] = None,
                  configuracao: Optional[ConfiguracaoLlm] = None) -> None:
    from src.sensitivity import mascarar
    entry = {"key": _analysis_key(query, configuracao), "analysis": result.model_dump(mode="json"), "llm": llm}
    if fallback is not None:
        entry.update({"fallback": fallback, "expires_at": time.time() + 300})
    masked, _ = mascarar(json.dumps(entry, ensure_ascii=False))
    arquivo_do_cache().parent.mkdir(parents=True, exist_ok=True)
    with arquivo_do_cache().open("a", encoding="utf8") as handle:
        handle.write(masked + "\n")


def _analisar_llm(query: str, cliente: Any, span: Any,
                  configuracao: Optional[ConfiguracaoLlm] = None) -> QueryAnalysisResult:
    span.extra["prompt_version"] = PROMPT_VERSION
    # Clientes injetados não consultam cache de produção.
    cacheable = cliente is None
    if cacheable:
        do_cache = _analise_do_cache(query, span, configuracao)
        if do_cache is not None:
            return do_cache
    data = _chamar_llm_de_analise(query, cliente, span, configuracao)
    normalized: list[str] = []
    intents = [_intencao_validada(original, query, normalized) for original in data["intencoes"]]
    span.extra["campos_normalizados"] = normalized
    if not 1 <= len(intents) <= 4:
        raise ValueError("Análise deve produzir entre uma e quatro intenções")
    result = QueryAnalysisResult(query_original=query, filtros=intents[0].filtros, intencoes=intents, metodo="llm")
    if cacheable:
        _gravar_cache(query, result, span.extra["llm"], configuracao=configuracao)
    return result


def _analise_do_cache(query: str, span: Any,
                      configuracao: Optional[ConfiguracaoLlm] = None) -> Optional[QueryAnalysisResult]:
    """Última análise guardada para a pergunta, se ainda vale; anota o acerto no span."""
    if not arquivo_do_cache().exists():
        return None
    modelo = (configuracao or config.atual().llm).generation_model
    key = _analysis_key(query, configuracao)
    for line in reversed(arquivo_do_cache().read_text(encoding="utf8").splitlines()):
        try:
            cached = json.loads(line)
            if cached.get("key") == key:
                if cached.get("expires_at", float("inf")) <= time.time():
                    continue
                result = QueryAnalysisResult.model_validate(cached["analysis"])
                span.extra["cache_hit"] = True
                span.extra["llm"] = {**cached.get("llm", {}), "llm_called": False,
                                     "chamadas_modelo": [], "uso_tokens": {"status": "cache"}}
                span.extra["llm_called"] = False
                span.extra["uso_tokens"] = {"status": "cache"}
                span.modelo = cached.get("llm", {}).get("model", modelo)
                if cached.get("fallback"):
                    span.status = "degradado"
                    span.extra["fallback"] = cached["fallback"]
                return result.model_copy(update={"query_original": query})
        except (ValueError, KeyError):
            continue
    return None


def _chamar_llm_de_analise(query: str, cliente: Any, span: Any,
                           configuracao: Optional[ConfiguracaoLlm] = None) -> dict[str, Any]:
    """Chama o LLM com o prompt de análise e devolve o JSON dele (ainda sem validar)."""
    from src.generate import _cliente_padrao, _texto_e_tokens
    modelo = (configuracao or config.atual().llm).generation_model
    span.modelo = modelo
    span.extra["cache_hit"] = False
    chamada = cliente or _cliente_padrao(_schema_analise(), configuracao)
    span.extra["llm_called"] = True
    span.extra["uso_tokens"] = {"status": "indisponivel", "fonte": "response.usage"}
    try:
        raw, usage = _texto_e_tokens(chamada([
            {"role": "system", "content": _PROMPT},
            {"role": "user", "content": f"Data da consulta: {date.today().isoformat()}. Corpus: v6, amostra principalmente de 2025.\nPergunta: {query}"},
        ]), extra=span.extra)
    finally:
        span.extra["llm"] = dict(getattr(chamada, "diagnosticos", {}))
        span.modelo = span.extra["llm"].get("model", modelo)
    span.tokens = usage
    return json.loads(raw)


def _intencao_validada(original: dict[str, Any], query: str, normalized: list[str]) -> QueryIntent:
    """Uma intenção do LLM, normalizada e conferida contra a pergunta.

    O LLM não pode inventar filtro: órgão, modalidade, fornecedor, CNPJ e ano
    precisam estar na pergunta, e conta só quando a pergunta pede conta. Senão,
    ``ValueError`` (a análise cai para as regras). ``normalized`` recebe os
    campos que foram movidos para o lugar certo do contrato.
    """
    row = dict(original)
    filtros = dict(row.get("filtros") or {})
    analiticos = dict(filtros.get("filtros_analiticos") or {})
    for campo in ("uf", "esfera", "municipio", "modalidade", "fornecedor", "orgao_nome", "unidade_nome", "categoria", "classe"):
        if campo in filtros:
            value = filtros.pop(campo)
            if campo in analiticos and analiticos[campo] != value:
                raise ValueError("Filtros contraditórios")
            analiticos[campo] = value
            normalized.append("filtros." + campo)
    if "termos_objeto" in filtros:
        value = filtros.pop("termos_objeto")
        if "termos_objeto" in row and row["termos_objeto"] != value:
            raise ValueError("Termos contraditórios")
        row["termos_objeto"] = value
        normalized.append("filtros.termos_objeto")
    filtros["filtros_analiticos"] = analiticos
    explicit = _analisar(row.get("pergunta", query))
    if explicit.orgao:
        filtros["orgao"] = explicit.orgao
        filtros["papel_orgao"] = explicit.papel_orgao
        normalized.append("orgao_papel_explicito")
    elif filtros.get("orgao"):
        raise ValueError("Filtro de órgão/unidade não explícito na pergunta")
    if ("estruturada" in row.get("bases", []) and filtros.get("referencia_temporal") is None
            and explicit.referencia_temporal is not None):
        filtros["referencia_temporal"] = explicit.referencia_temporal
        normalized.append("referencia_temporal_explicita")
    row["filtros"] = filtros
    intent = QueryIntent.model_validate(row)
    from src.structured_query import requer_calculo
    if intent.operacao != "buscar" and not requer_calculo(query):
        raise ValueError("Operação analítica não solicitada na pergunta")
    pergunta = _normalize(query)
    for campo in ("modalidade", "categoria", "classe", "fornecedor", "orgao_nome", "unidade_nome"):
        valor = intent.filtros.filtros_analiticos.get(campo)
        if valor and _normalize(str(valor)) not in pergunta:
            raise ValueError(f"Filtro {campo} não explícito na pergunta")
    cnpj_modelo = intent.filtros.filtros_analiticos.get("cnpj")
    cnpj_explicito = explicit.filtros_analiticos.get("cnpj")
    if cnpj_modelo and cnpj_modelo != cnpj_explicito:
        raise ValueError("Filtro CNPJ não explícito na pergunta")
    if intent.filtros.papel_cnpj and intent.filtros.papel_cnpj != explicit.papel_cnpj:
        raise ValueError("Papel do CNPJ não explícito na pergunta")
    if intent.filtros.ano is not None and str(intent.filtros.ano) not in query:
        raise ValueError("Ano não explícito na pergunta")
    return intent


def _schema_analise() -> dict:
    intent = QueryIntent.model_json_schema()
    defs = intent.pop("$defs", {})
    groups = ["esfera", "municipio", "uf", "modalidade", "fornecedor", "orgao_nome", "unidade_nome", "categoria", "classe", "mes_assinatura", "mes_publicacao"]
    filter_fields = [*groups, "cnpj"]
    filters = defs["QueryFilters"]["properties"]
    filters["filtros_analiticos"] = {"type": "object", "additionalProperties": False,
        "properties": {field: {"type": "string"} for field in filter_fields}}
    filters["metrica"] = {"anyOf": [{"enum": ["contagem", "soma", "media", "mediana", "minimo", "maximo"]}, {"type": "null"}]}
    filters["referencia_temporal"] = {"anyOf": [{"enum": ["assinatura", "publicacao", "resultado", "pca", "vigencia", "propostas"]}, {"type": "null"}]}
    filters["agrupamentos"] = {"type": "array", "items": {"enum": groups}}
    return {"type": "object", "additionalProperties": False, "required": ["intencoes"],
        "properties": {"intencoes": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"$ref": "#/$defs/QueryIntent"}}},
        "$defs": {**defs, "QueryIntent": intent}}
