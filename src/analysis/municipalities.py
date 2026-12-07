"""Município citado na pergunta e os municípios do RJ.

``_extrair_municipio`` acha na pergunta um município do snapshot (o filtro
``municipio``), sem confundir o Estado do Rio de Janeiro com a capital.
``_MUNICIPIOS_RJ`` e ``_municipio_em`` deixam o nome do órgão levar a cidade
inteira ("fundo municipal de saúde de maricá"), e ``_orgao_do_municipio`` dá o
nome com que o PNCP grava a prefeitura.

Separado de src/analysis/entities.py em 2026-12-07 sem mudar a lógica; os nomes
continuam importáveis de lá.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from src.analysis.catalog import _PONTUACAO, _catalogo_de_orgaos, _normalize, _tokens_de_nome
from src.domain.values_and_periods import Span


def _orgao_do_municipio(cidade: Sequence[str]) -> str:
    """Nome com que o PNCP grava a prefeitura: "MUNICIPIO DE MARICA" é a razão
    social do órgão ("PREFEITURA MUNICIPAL DE MARICA" é o nome da unidade). Vem
    do catálogo quando a cidade está nele; senão, "Município de <cidade>"."""
    chaves = _tokens_de_nome(" ".join(cidade))
    catalogo = _catalogo_de_orgaos()
    for nome, tokens in (zip(catalogo.nomes, catalogo.tokens) if catalogo else ()):
        if tokens[:1] == ("municipio",) and list(tokens[1:]) == chaves:
            return nome
    return "Município de " + " ".join(cidade)


# Palavras que só introduzem o nome do município/órgão: vão junto do trecho
# para não sobrarem soltas e virarem outro filtro ("do Município de Maricá"
# não pode achar um fornecedor que também é município).
_INTRODUTORES_DE_NOME = frozenset(
    "de do da dos das em no na nos nas municipio cidade prefeitura estado".split()
)


def _estender_para_tras(texto: str, span: Span) -> Span:
    """Puxa o início do trecho para trás enquanto a palavra anterior introduz nome."""
    inicio, fim = span
    for achado in reversed(list(re.finditer(r"\w+", texto[:inicio]))):
        palavra = _normalize(achado.group())
        if palavra not in _INTRODUTORES_DE_NOME:
            break
        inicio = achado.start()
    return (inicio, fim)


# Palavras que indicam que a menção é ao ESTADO, não ao município: "órgãos
# estaduais do Rio de Janeiro" é recorte estadual, e "Rio de Janeiro" é o nome
# dos dois. Sem isso, o filtro municipal apaga contratos de outros municípios
# fluminenses (os de ambulância, por exemplo, são de Paraty).
_ESCOPO_ESTADUAL = frozenset(
    "estado estadual estaduais estadualmente fluminense fluminenses "
    "poder governos governo".split()
)


# "Rio de Janeiro" é o nome do Estado e da capital. Sem um marcador de cidade,
# a menção é ao Estado ("órgãos públicos do Rio de Janeiro"); tratar como
# município recortaria o Estado inteiro para uma cidade e apagaria contratos de
# outros municípios fluminenses. Só o marcador explícito fecha o recorte.
_MARCADOR_DE_CIDADE = frozenset(
    "municipio municipio cidade prefeitura camara capital bairro municipais".split()
)


_NOME_DUPLICADO_ESTADO_CIDADE = frozenset({"rio de janeiro"})


def _em_escopo_estadual(texto: str, span: Span) -> bool:
    """True quando a menção ao município está num contexto de Estado."""
    palavras_antes = texto[:span[0]].split()[-4:]
    palavras_depois = texto[span[1]:].split()[:3]
    return any(_normalize(p) in _ESCOPO_ESTADUAL for p in palavras_antes + palavras_depois)


def _sem_marcador_de_cidade(texto: str, span: Span, valor: str) -> bool:
    """True quando "Rio de Janeiro" é citado sem sinal de que é a cidade."""
    if _normalize(valor) not in _NOME_DUPLICADO_ESTADO_CIDADE:
        return False
    janela = texto[max(0, span[0] - 40):span[1] + 4]
    return not any(_normalize(p) in _MARCADOR_DE_CIDADE for p in janela.split())


def _extrair_municipio(texto: str) -> tuple[Optional[str], Optional[Span]]:
    """Município do snapshot citado na pergunta, e o trecho que o citou.

    ``texto`` vem normalizado, então os nomes do catálogo também são
    normalizados antes de virar regex ("Maricá" casa com "marica"). Casa a
    sequência de palavras inteiras e fica com o mais longo quando um nome é
    parte do outro. Empate entre municípios diferentes não vira filtro.
    """
    catalogo = _catalogo_de_orgaos()
    if not catalogo or not texto:
        return None, None
    achados: list[tuple[str, Span]] = []
    for municipio in catalogo.municipios:
        palavras = [_normalize(p) for p in municipio.split()]
        padrao = r"(?<!\w)" + r"\W+".join(re.escape(p) for p in palavras) + r"(?!\w)"
        encontrado = re.search(padrao, texto)
        if encontrado:
            achados.append((municipio, encontrado.span()))
    if not achados:
        return None, None
    mais_longo = max(len(_tokens_de_nome(m)) for m, _ in achados)
    finalistas = [(m, s) for m, s in achados if len(_tokens_de_nome(m)) == mais_longo]
    if len({m for m, _ in finalistas}) != 1:
        return None, None  # empate: não escolhe o primeiro
    valor, span = finalistas[0]
    if _em_escopo_estadual(texto, span) or _sem_marcador_de_cidade(texto, span, valor):
        # Menção ao Estado ("órgãos estaduais do Rio de Janeiro"), ou nome
        # duplicado Estado/cidade sem marcador: não se recorta pela cidade.
        return None, None
    return valor, _estender_para_tras(texto, span)


# Os 92 municípios do RJ: depois de "de/do/da", entram inteiros no nome do
# órgão, com ou sem maiúscula ("fundo municipal de saúde de maricá",
# "prefeitura de são gonçalo"), mesmo que o órgão não esteja no corpus.
_MUNICIPIOS_RJ = tuple(
    sorted(
        (
            tuple(_normalize(nome).split())
            for nome in """
            Angra dos Reis|Aperibé|Araruama|Areal|Armação dos Búzios|Arraial do Cabo|Barra do Piraí|Barra Mansa
            |Belford Roxo|Bom Jardim|Bom Jesus do Itabapoana|Cabo Frio|Cachoeiras de Macacu|Cambuci
            |Campos dos Goytacazes|Cantagalo|Carapebus|Cardoso Moreira|Carmo|Casimiro de Abreu
            |Comendador Levy Gasparian|Conceição de Macabu|Cordeiro|Duas Barras|Duque de Caxias
            |Engenheiro Paulo de Frontin|Guapimirim|Iguaba Grande|Itaboraí|Itaguaí|Italva|Itaocara|Itaperuna
            |Itatiaia|Japeri|Laje do Muriaé|Macaé|Macuco|Magé|Mangaratiba|Maricá|Mendes|Mesquita|Miguel Pereira
            |Miracema|Natividade|Nilópolis|Niterói|Nova Friburgo|Nova Iguaçu|Paracambi|Paraíba do Sul|Paraty
            |Paty do Alferes|Petrópolis|Pinheiral|Piraí|Porciúncula|Porto Real|Quatis|Queimados|Quissamã|Resende
            |Rio Bonito|Rio Claro|Rio das Flores|Rio das Ostras|Rio de Janeiro|Santa Maria Madalena
            |Santo Antônio de Pádua|São Fidélis|São Francisco de Itabapoana|São Gonçalo|São João da Barra
            |São João de Meriti|São José de Ubá|São José do Vale do Rio Preto|São Pedro da Aldeia
            |São Sebastião do Alto|Sapucaia|Saquarema|Seropédica|Silva Jardim|Sumidouro|Tanguá|Teresópolis
            |Trajano de Moraes|Três Rios|Valença|Varre-Sai|Vassouras|Volta Redonda
            """.replace("\n", "").split("|")
            if nome.strip()
        ),
        key=len,
        reverse=True,
    )
)


def _municipio_em(tokens: Sequence[str], inicio: int) -> int:
    """Quantos tokens a partir de ``inicio`` formam um município do RJ (0 se nenhum)."""
    for municipio in _MUNICIPIOS_RJ:
        trecho = [_normalize(t.strip(_PONTUACAO)) for t in tokens[inicio: inicio + len(municipio)]]
        if tuple(trecho) == municipio:
            return len(municipio)
    return 0


# Primeira palavra de nome composto de cidade: parar nela corta o nome ao meio.
_COMECOS_DE_NOME_COMPOSTO = frozenset(
    "sao santa santo nova novo barra volta tres duque angra campos cabo bom porto paty "
    "engenheiro casimiro armacao silva sapucaia miguel conceicao".split()
)
