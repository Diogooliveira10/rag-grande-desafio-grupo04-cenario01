"""Análise da pergunta por regras: filtros de valor, período, órgão, esfera, modalidade e métrica.

Separado de src/query_analysis.py em 2026-11-29 sem mudar a lógica; os nomes
continuam importáveis de lá. As regras estão descritas no docstring de
``src/query_analysis.py``; a leitura de valores e períodos mora em
``src/domain/values_and_periods.py`` e a de órgão, município e fornecedor em
``src/analysis/entities.py``.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from src.analysis.entities import (
    _extrair_cnpjs,
    _extrair_fornecedor,
    _extrair_municipio,
    _extrair_orgao,
    _normalize,
    _tokens_de_nome,
)
from src.domain.values_and_periods import _ANO, _MES, Span, _extrair_periodo, _extrair_valores
from src.schema import QueryFilters


# --------------------------------------------------------------------------
# Citações de norma e números de processo: o ano delas não é o da pergunta
# --------------------------------------------------------------------------

_TIPO_NORMA = (
    r"(?:lei(?:\s+complementar)?|lc|decreto(?:-lei)?|portaria|resolucao|instrucao\s+normativa|in"
    r"|medida\s+provisoria|emenda\s+constitucional|deliberacao)"
)
_NAO_SAO_ORGAO = r"(?!(?:de|do|da|em|no|na|que|e|ou|a|o|para|sobre)\b)"
_NORMA_RE = re.compile(
    rf"\b{_TIPO_NORMA}\b"
    # órgão emissor ou esfera entre o tipo e o número: "IN SEGES/ME nº 65"
    rf"(?:\s+{_NAO_SAO_ORGAO}(?:federal|estadual|municipal|conjunta|[a-z]{{2,12}}(?:/[a-z]{{2,12}})?)){{0,2}}"
    r"\s*,?\s*(?:n[o°.]*|numero)?\s*\d[\d.]*"
    # artigo, inciso, parágrafo: "Lei 14.133, art. 75, inciso II, de 2021"
    r"(?:\s*,?\s*(?:art\.?|artigo|inciso|inc\.?|paragrafo|§)\s*[\w°]+)*"
    rf"(?:/\d{{2,4}}"
    rf"|\s*\(\s*de\s+{_ANO}\s*\)"
    # ", de 1º de abril de 2021", "de abril de 2021": a data é da norma.
    rf"|\s*,?\s*de\s+(?:\d{{1,2}}[o°]?\s+de\s+)?{_MES}\s+de\s+{_ANO}\b"
    # "de 2021" sozinho também, mas não o que abre um período ("de 2021 a 2023")
    rf"|\s*,?\s*de\s+{_ANO}\b(?!\s+(?:a|ate|e)\s+{_ANO})"
    rf"|\s*\({_ANO}\)"
    rf"|\s*,?\s*de\s+\d{{1,2}}/\d{{1,2}}/{_ANO}\b)?"
)
_NORMA_SEM_NUMERO_RE = re.compile(rf"\b{_TIPO_NORMA}\s+(?:de|do)\s+{_ANO}\b(?!\s+(?:a|ate|e)\s+{_ANO})")
_LEI_POR_NOME_RE = re.compile(
    r"\b(?:(?:nova\s+|antiga\s+)?lei\s+(?:geral\s+)?(?:de|do|da|das)\s+(?:licitacoes(?:\s+e\s+contratos(?:\s+administrativos)?)?"
    r"|responsabilidade\s+fiscal|acesso\s+a\s+informacao|improbidade(?:\s+administrativa)?"
    r"|diretrizes\s+orcamentarias|pregao|estatais|anticorrupcao)|lgpd|lrf|lai|ldo|loa)"
    r"(?:\s*,?\s*(?:n[o°.]*\s*)?\d[\d.]*(?:/\d{2,4})?)?"
    rf"\s*,?\s*(?:de\s+|\(\s*(?:de\s+)?|do\s+ano\s+de\s+)?{_ANO}\)?"
)
_PLANO_COM_ANO_RE = re.compile(rf"\b(?:ppa|plano\s+plurianual|agenda)\s+{_ANO}(?:\s*[-/–]\s*{_ANO})?\b")
_PROCESSO_RE = re.compile(
    r"\b(?:pregao|edital|processo|licitacao|dispensa|inexigibilidade|ata|contrato|concorrencia"
    r"|tomada\s+de\s+precos|convite|chamamento|leilao|srp)"
    r"(?:\s+(?:eletronico|presencial|publico|publica|de\s+registro\s+de\s+precos|de\s+precos|sei))*"
    r"\s*(?:n[o°.]*\s*)?\d[\d.\-]*/\d{2,4}\b"
    r"|\bn[o°]\.?\s*\d[\d.\-]*/\d{2,4}\b"
)


def _trechos_bloqueados(texto: str) -> list[Span]:
    """Normas, planos com ano no nome e números de processo."""
    regexes = (_NORMA_RE, _NORMA_SEM_NUMERO_RE, _LEI_POR_NOME_RE, _PLANO_COM_ANO_RE, _PROCESSO_RE)
    return [m.span() for regex in regexes for m in regex.finditer(texto)]


# Só o adjetivo (e "municípios" no plural, como esfera) indica esfera: "no
# município do Rio de Janeiro" é lugar, não filtro.
_ESFERAS = (
    ("estadual", r"\bestadua(?:l|is)\b"),
    ("municipal", r"\bmunicipa(?:l|is)\b|\bmunicipios\b"),
    ("federal", r"\bfedera(?:l|is)\b"),
)
# Norma sem número também não é esfera: "legislação federal", "lei estadual".
_NORMA_COM_ESFERA_RE = re.compile(
    r"\b(?:leis?|legislac(?:ao|oes)|decretos?|normas?|constituicao|regulamentos?|resoluc(?:ao|oes)|portarias?)"
    r"\s+(?:federa(?:l|is)|estadua(?:l|is)|municipa(?:l|is))\b"
)
# "Concorrência" e "dispensa" no sentido comum, não de modalidade.
_SENTIDO_COMUM_DE_MODALIDADE_RE = re.compile(
    r"\b(?:pouca|muita|baixa|alta|ampla|livre|sem|maior|menor|forte|fraca)\s+concorrencia\b"
    r"|\bconcorrencia\s+(?:entre|de\s+mercado|desleal|livre)\b"
    r"|\bdispensas?\s+(?:de\s+)?(?:garantia|servidor\w*|ponto|medica|licenca|pagamento|multa)\b"
)
# Modalidade da Lei 14.133, com o termo que o campo "modalidade" do PNCP
# contém (sem acento). A mais específica vem antes.
_MODALIDADES = (
    (r"\bpreg(?:ao|oes)\s+eletronicos?\b", "pregao eletronico"),
    (r"\bpreg(?:ao|oes)\s+presenciais\b|\bpreg(?:ao|oes)\s+presencial\b", "pregao presencial"),
    (r"\bpregao\b|\bpregoes\b", "pregao"),
    (r"\bdispensas?\b", "dispensa"),
    (r"\binexigibilidades?\b|\binexigive\w*", "inexigibilidade"),
    (r"\bconcorrencias?\b", "concorrencia"),
    (r"\bleil(?:ao|oes)\b", "leilao"),
    (r"\bcredenciamentos?\b", "credenciamento"),
    (r"\bdialogo\s+competitivo\b", "dialogo competitivo"),
)
# Modalidade só vira filtro em pergunta sobre os dados: com palavra de contrato
# ou compra, ou no plural com conta ("quantos pregões", "total das dispensas").
# "Quantas fases tem o pregão?" e "limites de valor para dispensa" são regra.
_PERGUNTA_SOBRE_CONTRATOS_RE = re.compile(
    r"\b(?:contratos|contratac(?:ao|oes)|compras?|gast\w*|contrat(?:ou|aram|ados|adas)|adquir\w*"
    r"|publicad[oa]s|homologad[oa]s|realizad[oa]s)\b"
)
_PERGUNTA_COM_CONTA_RE = re.compile(
    r"\b(?:quant[oa]s|quantidade|total|soma|media|medio|mediana|maiores|menores|ranking|valor(?:es)?)\b"
)
_VIGENCIA_RE = re.compile(r"\bvigent[es]*\b|\bvigencia\b|\bem vigor\b")
_REGISTRO_COM_VIGENCIA_RE = re.compile(r"\b(?:contratos?|atas?)\b")


def _analisar_com_trechos(query: str) -> tuple[QueryFilters, str, list[Span]]:
    """Filtros, texto normalizado e os trechos dele que viraram filtro."""
    if not isinstance(query, str) or not query.strip():
        return QueryFilters(), "", []
    texto = _normalize(query)
    bloqueados = _trechos_bloqueados(texto)
    valores = _extrair_valores(texto, bloqueados)
    periodo, expr_periodo = _extrair_periodo(texto, bloqueados + valores.numeros)
    cnpjs, expr_cnpj = _extrair_cnpjs(texto)
    # O CNPJ sai do resto da pergunta: senão vira termo do objeto no SQL.
    trechos = valores.expressoes + expr_periodo + expr_cnpj
    # "Quanto vale" é uma pergunta sobre valor, não objeto "vale" (mas
    # "vale transporte" continua sendo objeto). "No acervo" declara escopo.
    trechos += [m.span() for m in re.finditer(
        r"\bquanto\s+(?:vale|valem)\b|\b(?:n[oa]|d[oa]|neste|nesta|desse|deste)\s+acervo(?:\s+d[oe]\s+rio de janeiro)?\b",
        texto,
    )]
    # Métrica, agrupamento e referência saem do texto sem as expressões que já
    # viraram filtro: em "no máximo 50 mil" o "máximo" é filtro, não métrica.
    resto = _sem_trechos(texto, trechos)
    # Esfera e modalidade saem do texto sem filtros e sem citações de norma
    # ("Lei federal 14.133" não é esfera federal; "Lei do Pregão" não é
    # modalidade).
    sem_normas = _NORMA_COM_ESFERA_RE.sub(" ", _sem_trechos(texto, trechos + bloqueados))
    orgao, sigla, municipio, fornecedor, trechos_de_entidade = _entidades_da_pergunta(query, texto)
    trechos = trechos + trechos_de_entidade

    # A ordem de entrada vira a ordem dos filtros no SQL: esfera, município,
    # fornecedor, modalidade, CNPJ.
    analiticos: dict[str, str] = {}
    if esfera := _esfera_da_pergunta(sem_normas):
        analiticos["esfera"] = esfera
    if municipio and not (orgao and _normalize(municipio) in _normalize(orgao)):
        # "Prefeitura de Maricá" já prende no órgão: não repetir o município,
        # que sozinho traria os 23 órgãos da cidade em vez da prefeitura.
        analiticos["municipio"] = municipio
    if fornecedor:
        analiticos["fornecedor"] = fornecedor
    if modalidade := _modalidade_da_pergunta(sem_normas, orgao):
        analiticos["modalidade"] = modalidade
    if len(cnpjs) == 1:  # vários juntos é comparação: sem filtro
        analiticos["cnpj"] = cnpjs[0]
    if sigla:
        # "contratos da SEEDUC": o órgão vira o nome por extenso, e a sigla sai
        # do texto para não ser lida como objeto do contrato.
        trechos = trechos + [m.span() for m in re.finditer(rf"\b{re.escape(sigla)}\b", texto)]
    etapa_valor, medida_unitaria = _tipo_de_valor_da_pergunta(texto)
    filtros = QueryFilters(
        ano=periodo.ano,
        ano_final=periodo.ano_final,
        ano_desde=periodo.ano_desde,
        ano_ate=periodo.ano_ate,
        valor_min=valores.valor_min,
        valor_max=valores.valor_max,
        orgao=orgao,
        metrica=_metrica_da_pergunta(resto),
        agrupamentos=_agrupamentos_da_pergunta(resto),
        referencia_temporal=_referencia_da_pergunta(resto),
        filtros_analiticos=analiticos,
        papel_orgao=_papel_orgao(query, orgao),
        valor_min_exclusivo=valores.valor_min_exclusivo,
        valor_max_exclusivo=valores.valor_max_exclusivo,
        tipo_valor=etapa_valor or ("unitario" if medida_unitaria else None),
        tipo_medida="unitaria" if medida_unitaria else ("global" if etapa_valor else None),
        granularidade="item" if medida_unitaria else None,
        papel_cnpj=(_papel_cnpj(texto, expr_cnpj[0]) if len(cnpjs) == 1 else None),
    )
    return filtros, texto, trechos


def _metrica_da_pergunta(resto: str) -> Optional[str]:
    """Conta pedida (mediana, média, contagem, soma, máximo, mínimo); a primeira que casa vale."""
    if re.search(r"\b(?:media|medio)\b.*\b(?:por|unidade|item)\b", resto):
        return "media_unitaria"
    return next((valor for padrao, valor in (
        (r"\bmediana\b", "mediana"), (r"\b(?:media|medio)\b", "media"),
        (r"\b(?:quantos|quantas|quantidade)\b", "contagem"),
        # "Quanto a Fiotec recebeu/gastou?" pede valor, não contagem.
        (r"\b(?:soma|total|quanto)\b", "soma"),
        (r"\b(?:maior|maiores|maximo)\b", "maximo"), (r"\b(?:menor|menores|minimo)\b", "minimo"),
        (r"\bvalor\b", "soma"),
    ) if re.search(padrao, resto)), None)


def _agrupamentos_da_pergunta(resto: str) -> list[str]:
    """Campos pedidos com "por" ("por modalidade", "por órgão")."""
    return [campo for termo, campo in (
        ("modalidade", "modalidade"), ("municipio", "municipio"), ("orgao", "orgao_nome"),
        ("unidade", "unidade_nome"), ("categoria", "categoria"), ("classe", "classe"),
        ("esfera", "esfera"), ("fornecedor", "fornecedor"),
    ) if re.search(r"\bpor " + termo, resto)]


def _referencia_da_pergunta(resto: str) -> Optional[str]:
    """Qual data conta: assinatura, PCA, publicação, resultado ou vigência."""
    referencia = next((nome for termo, nome in (
        ("assinatura", "assinatura"), ("assinad", "assinatura"),
        ("pca", "pca"), ("publicac", "publicacao"), ("publicad", "publicacao"),
        ("resultado", "resultado"), ("homolog", "resultado"),
    ) if termo in resto), None)
    # "O que estava vigente em 2025?" pede a vigência das normas. Em pergunta
    # sobre contratos ou atas, "vigente" é a vigência deles e segue pelo
    # campo de sempre (data_vigencia). "Contratações" sozinha é o assunto
    # ("regras das contratações"), não o registro.
    if referencia is None and _VIGENCIA_RE.search(resto) and not _REGISTRO_COM_VIGENCIA_RE.search(resto):
        return "vigencia"
    return referencia


def _esfera_da_pergunta(sem_normas: str) -> Optional[str]:
    """Uma esfera citada vira filtro; várias juntas são comparação, sem filtro.

    "Por município" pede agrupamento, não filtro de esfera.
    """
    sem_agrupamento = re.sub(r"\bpor\s+(?:municipios?|orgaos?|esferas?)\b", " ", sem_normas)
    esferas = [nome for nome, padrao in _ESFERAS if re.search(padrao, sem_agrupamento)]
    return esferas[0] if len(esferas) == 1 else None


def _entidades_da_pergunta(query: str, texto: str) -> tuple[Optional[str], Optional[str], Optional[str],
                                                              Optional[str], list[Span]]:
    """Órgão (e a sigla), município e fornecedor citados, com os trechos que os citaram.

    Município e fornecedor viram o valor canônico do snapshot ("Volta Redonda",
    "empresa Cristália"), e o trecho que os citou sai dos termos de objeto. O
    fornecedor não olha dentro do que já é município/órgão.
    """
    orgao, sigla = _extrair_orgao(query)
    municipio, trecho_municipio = _extrair_municipio(texto)
    fornecedor, trecho_fornecedor = _extrair_fornecedor(
        texto, [s for s in (trecho_municipio,) if s], original=query)
    if fornecedor and orgao and trecho_fornecedor and re.search(
        r"\b(?:fornecedor(?:a)?|empresa|contratada)\s+(?:(?:a|o|da|do|de|e)\s+)*$",
        texto[:trecho_fornecedor[0]],
    ) and set(_tokens_de_nome(orgao)) & set(_tokens_de_nome(fornecedor)):
        # Uma entidade pode constar nos dois catálogos; o papel explicitamente
        # pedido prevalece, sem criar um segundo filtro por órgão.
        orgao, sigla = None, None
    trechos = [s for s in (trecho_municipio, trecho_fornecedor) if s]
    return orgao, sigla, municipio, fornecedor, trechos


def _modalidade_da_pergunta(sem_normas: str, orgao: Optional[str]) -> Optional[str]:
    """Modalidade citada que vira filtro.

    Só uma família ("pregões e dispensas" juntos é comparação), não negada, e
    numa pergunta sobre contratos ou com conta ("quantos pregões?").
    """
    sem_sentido_comum = _SENTIDO_COMUM_DE_MODALIDADE_RE.sub(" ", sem_normas)
    achadas = [(m, nome) for padrao, nome in _MODALIDADES if (m := re.search(padrao, sem_sentido_comum))]
    if len({nome.split()[0] for _, nome in achadas}) != 1:
        return None
    achada, nome = achadas[0]
    plural = achada.group().split()[0].endswith("s")
    negada = re.search(r"\bnao\b(?:\s+\w+){0,3}\s*$", sem_sentido_comum[: achada.start()])
    if not negada and (
        _PERGUNTA_SOBRE_CONTRATOS_RE.search(sem_sentido_comum)
        or (plural and (_PERGUNTA_COM_CONTA_RE.search(sem_sentido_comum) or orgao))
    ):
        return nome
    return None


def _tipo_de_valor_da_pergunta(texto: str) -> tuple[Optional[str], bool]:
    """Etapa do valor pedida (contratado, estimado, homologado) e se é preço unitário."""
    medida_unitaria = bool(re.search(
        r"\b(?:preco|valor)\s+unitari[oa]s?\b|\b(?:media|mediana|valor|preco)\b.*\bpor\s+(?:veiculo|ambulancia|quilo|quilograma|kg|unidade)s?\b",
        texto,
    ))
    etapa_valor = next((tipo for padrao, tipo in (
        (r"\bvalor(?:es)?\s+contratad[oa]s?\b", "contratado"),
        (r"\bvalor(?:es)?\s+estimad[oa]s?\b", "estimado"),
        (r"\b(?:valor|preco)(?:\s+unitari[oa]s?)?\s+homologad[oa]s?\b", "homologado"),
        (r"\bvalor(?:es)?\s+homologad[oa]s?\b", "homologado"),
    ) if re.search(padrao, texto)), None)
    return etapa_valor, medida_unitaria


def _papel_orgao(query: str, orgao: Optional[str]) -> Optional[str]:
    """Determina o papel da entidade em PCA quando a pergunta dá evidência."""
    if not orgao:
        return None
    texto = _normalize(query)
    if re.search(r"\borgaos?\b", texto):
        return "orgao"
    if re.search(r"\b(?:unidade(?:s)?(?:\s+responsave(?:l|is))?)\b", texto):
        return "unidade"
    pca = bool(re.search(r"\b(?:pca|plano\s+(?:anual\s+)?de\s+contratacoes)\b", texto))
    if pca and re.search(r"\bsecretarias?\b", texto):
        return "unidade"
    return None


def _papel_cnpj(texto: str, trecho: Span) -> Optional[str]:
    """Retorna o papel só quando a pergunta o associa expressamente ao CNPJ."""
    inicio, fim = trecho
    contexto = texto[max(0, inicio - 60):min(len(texto), fim + 40)]
    fornecedor = bool(re.search(r"\b(?:fornecedor(?:a)?|empresa|contratada)\b", contexto))
    orgao = bool(re.search(r"\b(?:orgao|contratante|unidade responsavel)\b", contexto))
    if fornecedor == orgao:  # nenhum papel ou menção contraditória
        return None
    return "fornecedor" if fornecedor else "orgao"


def _sem_trechos(texto: str, trechos: Sequence[Span]) -> str:
    caracteres = list(texto)
    for inicio, fim in trechos:
        caracteres[inicio:fim] = " " * (fim - inicio)
    return " ".join("".join(caracteres).split())


def _analisar(query: str) -> QueryFilters:
    return _analisar_com_trechos(query)[0]
