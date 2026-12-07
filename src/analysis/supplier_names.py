"""Fornecedor citado na pergunta, sem confundir o nome com o assunto do contrato.

"empresa Cristália", "da Medshore", "Contratos da Casa da Moeda". Só vira filtro
com gatilho ("empresa", "fornecedor"...), nome de duas palavras ou mais, ou
palavra que nos objetos dos contratos aparece quase sempre nos do próprio
fornecedor (``_palavras_dos_objetos``).

Separado de src/analysis/entities.py em 2026-12-07 sem mudar a lógica; os nomes
continuam importáveis de lá, menos ``_palavras_dos_objetos``: quem troca a
estatística num teste troca neste módulo, onde ``_extrair_fornecedor`` a usa.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Optional, Sequence

from src.analysis.catalog import (
    _NAO_SAO_NOME,
    _PALAVRAS_FUNCIONAIS,
    _VAZIAS_DE_NOME,
    _VERBOS_COMUNS_DEPOIS_DO_NOME,
    _Catalogo,
    _catalogo_de_orgaos,
    _normalize,
    _tokens_de_nome,
)
from src.analysis.organs import _SIGLAS_DE_ORGAO
from src.analysis.suppliers import APELIDOS_CONHECIDOS
from src.domain.values_and_periods import Span


# Palavras que acompanham o nome do fornecedor mas não o identificam: fora
# delas, "empresa Cristália" acha "CRISTALIA PRODUTOS QUIMICOS FARMACEUTICOS
# LTDA" sem precisar citar o nome inteiro.
_GENERICAS_DE_FORNECEDOR = frozenset(
    "ltda epp eireli sa me comercio industria produtos servicos assessoria "
    "representacoes distribuicao importacao exportacao consultoria engenharia "
    "construcoes equipamentos sistemas solucoes participacoes empreendimentos "
    "negocios grupo empresa fornecedor "
    # Palavras de órgão público: sozinhas não nomeiam um fornecedor. Na v7,
    # "Qual órgão, município/UF..." virava fornecedor "MUNICIPIO DE CASIMIRO
    # DE ABREU", o único com "municipio" no nome (A1 e A2 do golden set).
    "municipio municipios prefeitura prefeituras estado estadual governo secretaria "
    "camara fundo uf tecnologia limpeza urbana saude educacao informatica "
    "conservacao manutencao transporte alimentacao escolar material materiais "
    # "Defensoria Pública do Estado do Rio de Janeiro" virava o fornecedor
    # "CEAP RIO DE JANEIRO ... GESTÃO PÚBLICA" (pública + rio + janeiro).
    "publica publico publicas publicos".split()
)


# Palavra que anuncia que o que vem depois é o nome de um fornecedor. Sem uma
# delas (ou sem nome de duas palavras), não vira filtro: senão "com mais
# frequência" acharia "MED MAIS SOLUCOES..." por causa do "mais".
_GATILHOS_DE_FORNECEDOR = frozenset(
    "empresa fornecedor fornecedora firma comercial companhia sociedade "
    "industria laboratorio clinica hospital cooperativa associacao fundacao "
    "construtora transportadora distribuidora representante".split()
    # "órgão" não anuncia fornecedor: em "o órgão X", X é o contratante. Como
    # gatilho, "Qual é o órgão, a data de assinatura..." virava fornecedor
    # "LINK DATA INFORMÁTICA E SERVIÇOS LTDA" na v7 (I2 do golden set).
)


def _valor_do_catalogo(opcoes: Sequence[str], mencionados: Sequence[str]) -> Optional[str]:
    """Único valor do catálogo que contém todos os tokens citados.

    Token compara por igualdade depois de normalizar ("Cristália" ==
    "CRISTALIA"), não por prefixo: "contratos" não pode casar com "CONTRA".
    Empate entre valores diferentes ("Rio" casa "Rio de Janeiro" e "Rio das
    Ostras") devolve ``None``: não se escolhe o primeiro arbitrariamente.
    """
    if not mencionados:
        return None
    pedidos = [_normalize(m) for m in mencionados]
    casados = [valor for valor in opcoes
               if all(pedido in _tokens_de_nome(valor) for pedido in pedidos)]
    return casados[0] if len(casados) == 1 else None


# Mantém os nomes públicos dos apelidos conhecidos. Os demais vêm do catálogo
# e exigem contexto de nome; nunca disparam só porque a palavra está no texto.
_APELIDOS_DE_FORNECEDOR = APELIDOS_CONHECIDOS


# Apelido que também é palavra comum: só vale com inicial maiúscula na pergunta
# ("a Light recebeu"), não em "lâmpadas light".
_APELIDOS_SO_COM_MAIUSCULA = {"light": re.compile(r"\b(?:Light|LIGHT)\b")}


# Artigo ou contração logo antes do nome: "da Medshore", "a Cristália recebeu".
_ARTIGOS_ANTES_DE_NOME = frozenset("da do das dos a o as os pela pelo pelas pelos".split())


# Parcela dos objetos que citam a palavra cujo fornecedor também a tem no nome,
# para ela valer como nome de empresa: Cristália 92%; Light 24%, limpeza 4%,
# merenda e ambulância 0% (medido na v7 em 2026-10-19).
_PARCELA_MINIMA_DO_PROPRIO_FORNECEDOR = 0.8


@lru_cache(maxsize=1)
def _palavras_dos_objetos() -> Optional[dict[str, tuple[int, int]]]:
    """Palavra -> (objetos que a citam, quantos deles têm fornecedor com ela no nome).

    ``None`` sem a base. Uma palavra que é assunto de contrato ("merenda",
    "limpeza") não pode virar fornecedor só por coincidir com o nome de uma
    empresa; a marca citada no objeto dos próprios contratos ("medicamentos
    Cristália") pode.
    """
    catalogo = _catalogo_de_orgaos()
    if catalogo and catalogo.palavras_objetos is not None:
        return catalogo.palavras_objetos
    try:
        from src import structured_db

        linhas = structured_db.banco_padrao().consultar(
            "SELECT objeto_normalizado AS o, fornecedor AS f FROM contratacoes")
    except Exception:
        return None
    contagem: dict[str, list[int]] = {}
    for linha in linhas:
        fornecedor = _normalize(linha.get("f") or "")
        for palavra in set(re.findall(r"[a-z]{4,}", linha.get("o") or "")):
            par = contagem.setdefault(palavra, [0, 0])
            par[0] += 1
            par[1] += palavra in fornecedor
    return {palavra: (total, do_fornecedor) for palavra, (total, do_fornecedor) in contagem.items()}


def _nome_curto_de_fornecedor(palavra: str, todas: Sequence[tuple[str, int, int]], comeca: int) -> bool:
    """Uma palavra só, sem "empresa"/"fornecedor" antes, pode nomear o fornecedor?

    Só depois de artigo ("da Medshore"), com 5 letras ou mais, e se nos objetos
    dos contratos ela não aparece ou aparece quase sempre em contratos do próprio
    fornecedor. O fornecedor ainda precisa ser único no catálogo
    (``_valor_do_catalogo``). Sem a base para conferir, não aceita.
    """
    anterior = next((p for p, _, fim in reversed(todas) if fim <= comeca), None)
    if len(palavra) < 5 or anterior not in _ARTIGOS_ANTES_DE_NOME:
        return False
    palavras = _palavras_dos_objetos()
    if palavras is None:
        return False
    total, do_fornecedor = palavras.get(palavra, (0, 0))
    return total == 0 or do_fornecedor / total >= _PARCELA_MINIMA_DO_PROPRIO_FORNECEDOR


def _escrito_como_nome_proprio(citados: Sequence[str], original: Optional[str]) -> bool:
    """Toda palavra informativa do nome começa com maiúscula na pergunta original."""
    if not original:
        return False
    maiusculas = {_normalize(p) for p in re.findall(r"\w+", original) if p[:1].isupper()}
    informativas = [p for p in citados if p not in _PALAVRAS_FUNCIONAIS]
    return bool(informativas) and all(p in maiusculas for p in informativas)


def _parte_de_orgao_citado(citados: Sequence[str], catalogo: "_Catalogo",
                           todas: Sequence[tuple[str, int, int]]) -> bool:
    """As palavras do nome pertencem a um órgão do catálogo citado por inteiro na
    pergunta: "Banco Central do Brasil" é o órgão, não "UNIODONTO DO BRASIL CENTRAL"."""
    na_pergunta = {palavra for palavra, _, _ in todas}
    informativas = {p for p in citados if p not in _PALAVRAS_FUNCIONAIS}
    return any(tokens and set(tokens) <= na_pergunta and informativas <= set(tokens)
               for tokens in catalogo.tokens)


def _extrair_fornecedor(texto: str, bloqueados: Sequence[Span] = (), *,
                        original: Optional[str] = None) -> tuple[Optional[str], Optional[Span]]:
    """Fornecedor do snapshot citado na pergunta, e o trecho que o citou.

    Aceita nome parcial sem as palavras genéricas ("empresa Cristália"). Se
    vários fornecedores casam, não vira filtro. ``bloqueados`` são trechos já
    reconhecidos como outra coisa (o município, por exemplo): sem isso, "do
    Município de Maricá" acharia um fornecedor que também é município.
    """
    catalogo = _catalogo_de_orgaos()
    por_apelido = _fornecedor_por_apelido(texto, bloqueados, original)
    if por_apelido is not None:
        return por_apelido
    if not catalogo or not texto:
        return None, None

    def _valor(citados: list[str]) -> Optional[str]:
        if catalogo.indice_fornecedores is not None:
            return catalogo.indice_fornecedores.valor(citados)
        return _valor_do_catalogo(catalogo.fornecedores, citados)

    def _livre(inicio: int, fim: int) -> bool:
        return not any(comeca < fim and inicio < termina for comeca, termina in bloqueados)

    todas = [(palavra, achado.start(), achado.end()) for achado in re.finditer(r"\w+", texto)
             if (palavra := _normalize(achado.group()))]
    palavras = [(p, i, f) for p, i, f in todas if _livre(i, f)]
    # Só vira filtro com gatilho antes do nome ("empresa Cristália") ou com
    # nome de duas palavras ou mais ("Cristalia Produtos Quimicos").
    for inicio_palavra, (primeira, comeca, termina) in enumerate(palavras):
        if (primeira in _GENERICAS_DE_FORNECEDOR or primeira in _NAO_SAO_NOME
                or primeira in _VERBOS_COMUNS_DEPOIS_DO_NOME or len(primeira) < 4
                or not primeira[0].isalpha() or primeira in _SIGLAS_DE_ORGAO):
            continue
        anteriores = [p for p, i, f in todas if f <= comeca and p not in _VAZIAS_DE_NOME]
        tem_gatilho = bool(anteriores) and anteriores[-1] in _GATILHOS_DE_FORNECEDOR
        citados = [primeira]
        span: Span = (comeca, termina)
        for palavra, pos_inicio, pos_fim in palavras[inicio_palavra + 1: inicio_palavra + 6]:
            if palavra in _GENERICAS_DE_FORNECEDOR or palavra in _VAZIAS_DE_NOME:
                continue
            if _valor(citados + [palavra]) is None:
                break
            citados.append(palavra)
            span = (span[0], pos_fim)
        if not tem_gatilho and _parece_assunto_de_contrato(citados, original, catalogo, todas):
            continue
        if len(citados) < 2 and not tem_gatilho and not _nome_curto_de_fornecedor(primeira, todas, comeca):
            continue
        valor = _valor(citados)
        if valor is None and catalogo.apelidos:
            valor = catalogo.apelidos.get(primeira) if len(citados) == 1 else None
        if valor is not None:
            return valor, span
    return None, None


def _fornecedor_por_apelido(texto: str, bloqueados: Sequence[Span],
                            original: Optional[str]) -> Optional[tuple[str, Span]]:
    """Apelido conhecido de fornecedor fora dos trechos bloqueados; alguns só valem com maiúscula."""
    if not texto:
        return None
    for achado in re.finditer(r"\w+", texto):
        chave = _normalize(achado.group())
        apelido = _APELIDOS_DE_FORNECEDOR.get(chave)
        exige_maiuscula = _APELIDOS_SO_COM_MAIUSCULA.get(chave)
        if apelido and exige_maiuscula and original is not None and not exige_maiuscula.search(original):
            continue
        if apelido and not any(comeca < achado.end() and achado.start() < termina
                               for comeca, termina in bloqueados):
            return apelido, achado.span()
    return None


def _parece_assunto_de_contrato(citados: list[str], original: Optional[str], catalogo: Any,
                                todas: list[tuple[str, int, int]]) -> bool:
    """As palavras citadas são assunto comum de contrato, não o nome do fornecedor.

    Uma primeira palavra comum não basta para descartar um nome composto, e um
    nome escrito como nome próprio também não: "casa" e "moeda" são assunto de
    contrato, mas "Contratos da Casa da Moeda" cita a empresa; "contratos de
    merenda escolar" continua sendo assunto.
    """
    palavras_objetos = _palavras_dos_objetos() or {}
    frequencias = [palavras_objetos.get(p, (0, 0)) for p in citados
                   if p not in _PALAVRAS_FUNCIONAIS]
    return bool(frequencias and all(total and proprio / total < _PARCELA_MINIMA_DO_PROPRIO_FORNECEDOR
                                    for total, proprio in frequencias)
                and not (len(citados) >= 2 and _escrito_como_nome_proprio(citados, original)
                         and not _parte_de_orgao_citado(citados, catalogo, todas)))
