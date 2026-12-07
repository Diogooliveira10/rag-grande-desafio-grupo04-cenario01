"""Órgão citado na pergunta: pelo nome a partir de um gatilho, ou pela sigla.

"Prefeitura de Maricá", "Secretaria de Estado de Saúde", "SEEDUC", "TCE-RJ".
O nome é lido palavra por palavra a partir do gatilho (``_LeitorDeOrgao``) e
conferido no catálogo do corpus; sem o catálogo, só os gatilhos fortes
("secretaria", "tribunal"...) ainda formam nome.

Separado de src/analysis/entities.py em 2026-12-07 sem mudar a lógica; os nomes
continuam importáveis de lá.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from src.analysis.catalog import (
    _FIM_DO_NOME_DO_ORGAO,
    _NAO_SAO_NOME,
    _PALAVRAS_FUNCIONAIS,
    _PONTUACAO,
    _VERBOS_COMUNS_DEPOIS_DO_NOME,
    _catalogo_de_orgaos,
    _normalize,
)
from src.analysis.municipalities import _COMECOS_DE_NOME_COMPOSTO, _municipio_em, _orgao_do_municipio


_GATILHOS_ORGAO = frozenset(
    """
    secretaria prefeitura ministerio tribunal instituto fundacao autarquia universidade
    departamento camara assembleia orgao agencia fundo comando banco defensoria municipio
    procuradoria controladoria policia companhia empresa conselho
    """.split()
)


# Gatilho que só vale com a palavra seguinte: "empresa pública", não "a empresa X".
_GATILHO_EXIGE = {"empresa": frozenset({"publica", "municipal", "estadual"})}


# Gatilho + palavra que não é órgão, mesmo com maiúscula ("Banco de Preços" é
# ferramenta de pesquisa de preços).
_NAO_E_ORGAO = frozenset(
    {
        ("banco", "precos"), ("banco", "preco"), ("banco", "dados"), ("banco", "horas"),
        ("banco", "sangue"), ("camara", "ar"), ("fundo", "reserva"),
    }
)


# Adjetivos logo depois do gatilho: "Secretaria Municipal de Saúde", "Polícia
# Militar", "Defensoria Pública", "Procuradoria Geral".
_QUALIFICADORES_DE_ORGAO = frozenset(
    """
    municipal estadual federal nacional regional geral publica publico especial executiva
    executivo militar civil legislativa metropolitana superior extraordinaria central
    """.split()
)


# Dentro do nome só entram estas conectoras ("Secretaria de Ciência e
# Tecnologia", "Tribunal de Contas do Estado"). "No", "na", "em" encerram o
# nome: "Secretaria de Saúde no PCA" é a Secretaria de Saúde.
_PALAVRA_CONECTORA = frozenset({"de", "do", "da", "dos", "das", "e"})


# Como o PNCP grava: "Prefeitura de Niterói" aparece como "MUNICIPIO DE NITEROI".
_SINONIMOS_DE_ORGAO = {"prefeitura": "municipio"}


# Siglas de órgãos do RJ, pelo nome que aparece no PNCP.
_SIGLAS_DE_ORGAO = {
    "seeduc": "Secretaria de Estado de Educação",
    "ses": "Secretaria de Estado de Saúde",
    "sefaz": "Secretaria de Estado de Fazenda",
    "seplag": "Secretaria de Estado de Planejamento e Gestão",
    "seap": "Secretaria de Estado de Administração Penitenciária",
    "dpe": "Defensoria Pública do Estado",
    "dperj": "Defensoria Pública do Estado",
    "pge": "Procuradoria Geral do Estado",
    "tce": "Tribunal de Contas do Estado",
    "tcerj": "Tribunal de Contas do Estado",
    "tjrj": "Tribunal de Justiça do Estado do Rio de Janeiro",
    "mprj": "Ministério Público do Estado do Rio de Janeiro",
    "alerj": "Assembleia Legislativa do Estado do Rio de Janeiro",
    "detran": "Departamento de Trânsito",
    "cedae": "Companhia Estadual de Águas e Esgotos",
    "uerj": "Universidade do Estado do Rio de Janeiro",
    "uenf": "Universidade Estadual do Norte Fluminense",
    "faetec": "Fundação de Apoio à Escola Técnica",
    "pmerj": "Polícia Militar do Estado do Rio de Janeiro",
    "pcerj": "Polícia Civil do Estado do Rio de Janeiro",
    "cbmerj": "Corpo de Bombeiros Militar do Estado do Rio de Janeiro",
    "inea": "Instituto Estadual do Ambiente",
    "degase": "Departamento Geral de Ações Socioeducativas",
    # Órgãos federais com sede no RJ
    "fiocruz": "Fundação Oswaldo Cruz",
    "ufrj": "Universidade Federal do Rio de Janeiro",
    "uff": "Universidade Federal Fluminense",
    "unirio": "Universidade Federal do Estado do Rio de Janeiro",
    "ufrrj": "Universidade Federal Rural do Rio de Janeiro",
    "inca": "Instituto Nacional de Câncer",
}


def _token_casa(da_pergunta: str, do_nome: str) -> bool:
    """Igual, ou abreviado no nome ("SECRET ESTADO SAÚDE")."""
    if da_pergunta == do_nome:
        return True
    return len(do_nome) >= 4 and len(da_pergunta) >= 4 and (
        da_pergunta.startswith(do_nome) or do_nome.startswith(da_pergunta)
    )


def _orgao_do_catalogo(chaves: Sequence[str], exigir_algum: Sequence[str] = ()) -> Optional[str]:
    """Primeiro órgão do catálogo que contém todas as palavras-chave (e, se
    pedido, ao menos uma de ``exigir_algum``)."""
    catalogo = _catalogo_de_orgaos()
    if not catalogo or not chaves:
        return None
    for nome, tokens in zip(catalogo.nomes, catalogo.tokens):
        if exigir_algum and not any(token in exigir_algum for token in tokens):
            continue
        if all(any(_token_casa(chave, token) for token in tokens) for chave in chaves):
            return nome
    return None


def _sem_pista_de_maiuscula(tokens: Sequence[str]) -> bool:
    """Pergunta TODA EM MAIÚSCULAS ou Toda Com Inicial Maiúscula: a maiúscula
    não indica nome próprio. Numa frase normal, "de", "da", "em" vêm em
    minúscula, mesmo com muitos nomes próprios."""
    palavras = [t for t in (tok.strip(_PONTUACAO) for tok in tokens) if t[:1].isalpha()]
    if not palavras:
        return True
    if not any(c.islower() for p in palavras for c in p):
        return True
    funcionais = [p for p in palavras if p.lower() in _PALAVRAS_FUNCIONAIS]
    if funcionais:
        return sum(p[0].isupper() for p in funcionais) / len(funcionais) >= 0.5
    return sum(p[0].isupper() for p in palavras) / len(palavras) >= 0.8


def _nome_a_partir_do_gatilho(tokens: Sequence[str], indice: int, sem_caixa: bool) -> Optional[str]:
    """Nome do órgão que começa no gatilho ("Prefeitura", "Secretaria"...), ou ``None``."""
    return _LeitorDeOrgao(tokens, indice, sem_caixa).ler()


class _LeitorDeOrgao:
    """Lê o nome do órgão palavra por palavra a partir do gatilho.

    O nome cresce enquanto continua correspondendo a um órgão do corpus ou é
    nome próprio; município do RJ entra inteiro; pontuação, palavra de fim ou
    conectora sem nome depois encerram. ``ler`` decide no fim se o que foi lido
    é um órgão.
    """

    def __init__(self, tokens: Sequence[str], indice: int, sem_caixa: bool) -> None:
        self.tokens, self.indice, self.sem_caixa = tokens, indice, sem_caixa
        self.gatilho = _normalize(self.limpa(indice))
        self.palavras = [self.limpa(indice)]
        self.chaves = [_SINONIMOS_DE_ORGAO.get(self.gatilho, self.gatilho)]
        self.cursor = indice + 1
        self._ler_qualificadores()
        self.inicio_do_nome = len(self.chaves)
        self.com_maiuscula: list[bool] = []
        self.parou_em_palavra_colada = False
        self.antes_do_municipio: Optional[list[str]] = None
        self.cidade: Optional[list[str]] = None

    def limpa(self, i: int) -> str:
        return self.tokens[i].strip(_PONTUACAO) if i < len(self.tokens) else ""

    def nome_proprio(self, palavra: str) -> bool:
        # Inicial maiúscula numa frase normal; SIGLA toda em maiúscula não conta.
        return not self.sem_caixa and palavra[:1].isupper() and not (len(palavra) > 1 and palavra.isupper())

    def confere(self, nome: Sequence[str]) -> Optional[str]:
        """O nome existe no corpus? Para prefeitura, bastam as palavras da
        cidade num órgão municipal ("Câmara Municipal de São Gonçalo"); para
        cabeças fortes, as palavras do nome; para as demais ("câmara",
        "fundo", "comando"), a cabeça também tem de estar no nome."""
        if self.gatilho in ("prefeitura", "municipio"):
            return _orgao_do_catalogo(nome, exigir_algum=("municipio", "municipal", "prefeitura"))
        if self.gatilho in _GATILHOS_FORTES:
            return _orgao_do_catalogo(nome)
        return _orgao_do_catalogo(list(self.chaves[:self.inicio_do_nome]) + list(nome))

    def _ler_qualificadores(self) -> None:
        while self.cursor < len(self.tokens) and _normalize(self.limpa(self.cursor)) in _QUALIFICADORES_DE_ORGAO:
            self.palavras.append(self.limpa(self.cursor))
            self.chaves.append(_normalize(self.limpa(self.cursor)))
            self.cursor += 1

    def ler(self) -> Optional[str]:
        while self.cursor < len(self.tokens):
            if not self._avancar():
                break
        return self._veredito()

    def _avancar(self) -> bool:
        """Lê a próxima palavra (ou grupo) do nome; ``False`` quando o nome acabou."""
        tokens, cursor = self.tokens, self.cursor
        if tokens[cursor - 1][-1:] in _PONTUACAO or tokens[cursor][:1] in "(\"'“‘":
            return False  # vírgula, ponto, aspas ou "(SES)" encerram o nome
        palavra = self.limpa(cursor)
        normal = _normalize(palavra)
        if not palavra or normal in _FIM_DO_NOME_DO_ORGAO:
            return False
        if normal in ("de", "do", "da") and (tamanho := _municipio_em(tokens, cursor + 1)):
            self._ler_municipio(palavra, tamanho)
            return True
        passo_lido = self._proximo_passo(palavra, normal)
        if passo_lido is None:
            return False
        novas_palavras, novas_chaves, passo = passo_lido
        fim = cursor + passo
        if novas_chaves[-1] == "rio" and [_normalize(self.limpa(fim)), _normalize(self.limpa(fim + 1))] == ["de", "janeiro"]:
            novas_palavras += [self.limpa(fim), self.limpa(fim + 1)]  # "Rio de Janeiro" é um nome só
            novas_chaves.append("janeiro")
            fim += 2
        # Cresce se ainda corresponde a um órgão do corpus, ou se é nome próprio.
        if not (self.confere(self.chaves[self.inicio_do_nome:] + novas_chaves)
                or self.nome_proprio(novas_palavras[-1])):
            self.parou_em_palavra_colada = passo == 1
            return False
        self.palavras += novas_palavras
        self.chaves += novas_chaves
        self.com_maiuscula.append(self.nome_proprio(novas_palavras[-1]))
        self.cursor = fim
        return True

    def _ler_municipio(self, palavra: str, tamanho: int) -> None:
        """Município do RJ: entra inteiro e confirmado ("de são gonçalo", "de maricá")."""
        cursor = self.cursor
        nome_da_cidade = [self.limpa(i) for i in range(cursor + 1, cursor + 1 + tamanho)]
        if self.antes_do_municipio is None:
            self.antes_do_municipio = list(self.chaves[self.inicio_do_nome:])
            self.cidade = nome_da_cidade
        self.palavras += [palavra] + nome_da_cidade
        self.chaves += [_normalize(p) for p in nome_da_cidade]
        self.com_maiuscula.append(True)
        self.cursor += 1 + tamanho

    def _proximo_passo(self, palavra: str, normal: str) -> Optional[tuple[list[str], list[str], int]]:
        """Palavras e chaves candidatas e quantos tokens elas ocupam; ``None`` encerra."""
        if normal in _PALAVRA_CONECTORA:
            seguinte = self.limpa(self.cursor + 1)
            normal_seguinte = _normalize(seguinte)
            if (
                not seguinte
                or not seguinte[0].isalpha()
                or normal_seguinte in _NAO_SAO_NOME
                or normal_seguinte in _PALAVRA_CONECTORA
                or (normal == "e" and normal_seguinte in _GATILHOS_ORGAO)
            ):
                return None  # "de 2025", "de qual", "e da Prefeitura", "e o valor"
            return [palavra, seguinte], [normal_seguinte], 2
        if (
            palavra[:1].isalpha()
            and normal not in _GATILHOS_ORGAO
            and normal not in _NAO_SAO_NOME
            and len(self.chaves) > self.inicio_do_nome or self.nome_proprio(palavra)
        ) and normal not in _GATILHOS_ORGAO:
            # Palavra colada, sem conectora: "Prefeitura Niterói", "são gonçalo".
            return [palavra], [normal], 1
        return None

    def _veredito(self) -> Optional[str]:
        """O que foi lido é um órgão? Devolve o nome, ou ``None``."""
        gatilho, chaves, inicio_do_nome = self.gatilho, self.chaves, self.inicio_do_nome
        if gatilho in ("prefeitura", "municipio") and self.antes_do_municipio is None and chaves[inicio_do_nome:] == ["rio"]:
            return _orgao_do_municipio(["Rio", "de", "Janeiro"])  # "Prefeitura do Rio"
        if self.antes_do_municipio is not None:
            return self._veredito_com_municipio()
        if self.parou_em_palavra_colada and chaves[-1] in _COMECOS_DE_NOME_COMPOSTO:
            return None  # "prefeitura de são" + palavra que não deu para confirmar: nome pela metade
        if chaves[-1] in _CONTINUA_SEM_CATALOGO and _normalize(self.limpa(self.cursor)) in ("de", "do", "da"):
            # "secretaria de estado" + "de educação" que não está no corpus: nome incompleto.
            return _nome_sem_catalogo(self.tokens, self.indice) if gatilho in _GATILHOS_FORTES else None
        if len(chaves) > inicio_do_nome and (self.confere(chaves[inicio_do_nome:]) or all(self.com_maiuscula)):
            return " ".join(self.palavras)
        if (len(chaves) == inicio_do_nome > 1 and gatilho in _GATILHOS_FORTES
                and all(self.nome_proprio(p) for p in self.palavras[1:])):
            return " ".join(self.palavras)  # "Defensoria Pública", "Procuradoria Geral"
        if gatilho in _GATILHOS_FORTES:
            return _nome_sem_catalogo(self.tokens, self.indice)
        return None  # "órgão federal", ou nome em minúsculas que não existe no corpus: "banco de sangue"

    def _veredito_com_municipio(self) -> Optional[str]:
        gatilho, antes = self.gatilho, self.antes_do_municipio
        # "Prefeitura (Municipal) de X", "Prefeitura da Cidade do X", "Município
        # de X": o órgão é gravado como "MUNICIPIO DE X", e o filtro "contém"
        # não casaria "Prefeitura de Maricá" com ele.
        if gatilho in ("prefeitura", "municipio") and antes in ([], ["cidade"]) and self.cidade:
            return _orgao_do_municipio(self.cidade)
        # Com município: vale para prefeitura/câmara/cabeça forte, ou se o que
        # vem antes da cidade existe no corpus ("fundo municipal de saúde").
        # "banco de sangue de niterói" não.
        if (
            gatilho in ("prefeitura", "municipio", "camara")
            or gatilho in _GATILHOS_FORTES
            or not antes
            or self.confere(antes)
            or all(self.com_maiuscula)
        ):
            return " ".join(self.palavras)
        return None


# Cabeças de nome que quase nunca são substantivo comum: sem catálogo, o nome
# ainda é lido, mas só um nível ("procuradoria geral do estado").
_GATILHOS_FORTES = frozenset(
    "secretaria ministerio tribunal defensoria procuradoria controladoria policia assembleia companhia autarquia".split()
)


_CONTINUA_SEM_CATALOGO = frozenset({"estado", "governo"})


def _nome_sem_catalogo(tokens: Sequence[str], indice: int) -> Optional[str]:
    def limpa(i: int) -> str:
        return tokens[i].strip(_PONTUACAO) if i < len(tokens) else ""

    palavras = [limpa(indice)]
    cursor = indice + 1
    while cursor < len(tokens) and _normalize(limpa(cursor)) in _QUALIFICADORES_DE_ORGAO:
        palavras.append(limpa(cursor))
        cursor += 1
    niveis = 0
    while cursor + 1 < len(tokens) and niveis < 2:
        if tokens[cursor - 1][-1:] in _PONTUACAO or tokens[cursor][:1] in "(\"'“‘":
            break
        conectora, palavra = _normalize(limpa(cursor)), limpa(cursor + 1)
        normal = _normalize(palavra)
        if (
            conectora not in ("de", "do", "da", "dos", "das")
            or not palavra[:1].isalpha()
            or normal in _NAO_SAO_NOME
            or normal in _PALAVRA_CONECTORA
            or normal in _GATILHOS_ORGAO
        ):
            break
        palavras += [limpa(cursor), palavra]
        cursor += 2
        if normal == "rio" and [_normalize(limpa(cursor)), _normalize(limpa(cursor + 1))] == ["de", "janeiro"]:
            palavras += [limpa(cursor), limpa(cursor + 1)]
            cursor += 2
        niveis += 1
        if _normalize(limpa(cursor)) in ("de", "do", "da") and (tamanho := _municipio_em(tokens, cursor + 1)):
            # "secretaria municipal de saúde de niterói": o município entra.
            palavras += [limpa(i) for i in range(cursor, cursor + 1 + tamanho)]
            break
        if normal not in _CONTINUA_SEM_CATALOGO and normal != "rio":
            # "secretaria de ciência e tecnologia": um "e" + palavra ainda entra.
            seguinte = _normalize(limpa(cursor + 1))
            if (
                _normalize(limpa(cursor)) == "e"
                and limpa(cursor + 1)[:1].isalpha()
                and tokens[cursor - 1][-1:] not in _PONTUACAO
                and seguinte not in _NAO_SAO_NOME
                and seguinte not in _PALAVRA_CONECTORA
                and seguinte not in _GATILHOS_ORGAO
                and seguinte not in _VERBOS_COMUNS_DEPOIS_DO_NOME
            ):
                palavras += [limpa(cursor), limpa(cursor + 1)]
            break  # "secretaria de saúde", não "secretaria de saúde de ambulâncias"
    return " ".join(palavras) if len(palavras) > 1 and niveis else None


def _sigla_de_orgao(tokens: Sequence[str]) -> tuple[Optional[str], Optional[str]]:
    """(nome do órgão, sigla como está no texto normalizado) para SEEDUC, TCE-RJ, FESAUDE..."""
    catalogo = _catalogo_de_orgaos()
    for bruto in tokens:
        token = bruto.strip(_PONTUACAO)
        for parte in re.split(r"[-/]", token):
            normal = _normalize(parte)
            if normal in _SIGLAS_DE_ORGAO:
                return _SIGLAS_DE_ORGAO[normal], _normalize(token)
            if catalogo and parte.isupper() and len(parte) >= 2 and normal in catalogo.siglas:
                return catalogo.siglas[normal], _normalize(token)
    return None, None


def _extrair_orgao(query_original: str) -> tuple[Optional[str], Optional[str]]:
    """Nome do órgão citado na pergunta, e a sigla usada (ou None).

    Começa numa palavra de início de nome ("secretaria", "prefeitura",
    "fundo"...), com ou sem maiúscula, e segue por adjetivos ("municipal") e
    por "de/do/da/dos/das/e" + nome, enquanto o nome corresponde a um órgão do
    corpus ou é nome próprio. Sem gatilho, aceita sigla conhecida (SEEDUC,
    SES, DPE...) ou que apareça no nome de um órgão do corpus (FESAUDE).
    """
    tokens = query_original.split()
    sem_caixa = _sem_pista_de_maiuscula(tokens)
    for indice, bruto in enumerate(tokens):
        gatilho = _normalize(bruto.strip(_PONTUACAO))
        if gatilho not in _GATILHOS_ORGAO:
            continue
        anterior = _normalize(tokens[indice - 1].strip(_PONTUACAO)) if indice else ""
        if gatilho in {"municipio", "cidade"} and anterior in {"no", "na", "em", "nos", "nas"}:
            # "no município do Rio" é dimensão territorial; não o órgão
            # MUNICIPIO DE RIO DE JANEIRO.
            continue
        depois = [_normalize(t.strip(_PONTUACAO)) for t in tokens[indice + 1: indice + 3]]
        if gatilho in _GATILHO_EXIGE and (not depois or depois[0] not in _GATILHO_EXIGE[gatilho]):
            continue
        if len(depois) == 2 and depois[0] in _PALAVRA_CONECTORA and (gatilho, depois[1]) in _NAO_E_ORGAO:
            continue
        nome = _nome_a_partir_do_gatilho(tokens, indice, sem_caixa)
        if nome:
            return nome, None
    nome, sigla = _sigla_de_orgao(tokens)
    if nome:
        return nome, sigla
    # Fallback: palavras de gatilho não formaram nome completo, mas o corpus
    # pode ter o órgão. Ex.: "BANCO CENTRAL DO BRASIL" — "central" não era
    # qualificador, então o nome parou em "banco". Tenta com os tokens a
    # partir do gatilho.
    for indice, bruto in enumerate(tokens):
        gatilho = _normalize(bruto.strip(_PONTUACAO))
        if gatilho not in _GATILHOS_ORGAO:
            continue
        palavras = [_normalize(t.strip(_PONTUACAO)) for t in tokens[indice:] if _normalize(t.strip(_PONTUACAO)) not in _NAO_SAO_NOME]
        nome = _orgao_do_catalogo(palavras)
        if nome:
            return nome, None
    return None, None
