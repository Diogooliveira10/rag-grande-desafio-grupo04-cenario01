"""Catálogo do corpus e as palavras com que os nomes da pergunta são comparados.

O catálogo (data/config/orgaos_corpus.json, gravado por
``src.analysis.entities.gerar_catalogo_de_orgaos``) traz os nomes de órgão, as
siglas, os municípios e os fornecedores do snapshot. Órgão, município e
fornecedor o leem por ``_catalogo_de_orgaos``; a normalização e as listas de
palavras que não são nome valem para os três.

Separado de src/analysis/entities.py em 2026-12-07 sem mudar a lógica; os nomes
continuam importáveis de lá, menos ``ORGAOS_CORPUS_PATH``: ele mora só aqui
(quem troca o catálogo num teste troca neste módulo e limpa o cache de
``_catalogo_de_orgaos``).
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

from src.analysis.suppliers import IndiceFornecedores


def _normalize(texto: str) -> str:
    dobrado = texto.casefold()
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", dobrado)
        if not unicodedata.combining(caractere)
    )
    return " ".join(sem_acentos.split())


# Palavras que encerram o nome mesmo com maiúscula ("Prefeitura De Maricá Em
# 2025"): preposições de lugar e siglas/termos do sistema que vêm depois dele.
_FIM_DO_NOME_DO_ORGAO = frozenset(
    "em no na nos nas pelo pela pelos pelas para "
    "pca pncp sei siga lei decreto portaria edital pregao ata atas contrato contratos".split()
)


# Palavras que não fazem parte de nome de órgão, mesmo depois de "de".
_NAO_SAO_NOME = frozenset(
    """
    qual quais quanto quantos quantas que como onde quando cujo cuja contratacao contratacoes
    compra compras valor valores acima abaixo maior menor maiores menores total media mediana
    ano anos mes meses ate entre mais menos todos todas algum alguma cada outro outros
    o a os as um uma
    janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro
    """.split()
) | _FIM_DO_NOME_DO_ORGAO


# Depois de "nome e", palavras que começam outra oração: "secretaria de saúde e
# informe", "e compare", "e liste".
_VERBOS_COMUNS_DEPOIS_DO_NOME = frozenset(
    "informe informar compare comparar liste listar mostre mostrar diga traga some calcule qual quais quanto".split()
)


_PONTUACAO = ".,;:!?()\"'“”‘’"


_PALAVRAS_FUNCIONAIS = frozenset("de da do das dos em no na e a o os as que para com por pela pelo".split())


# src/analysis/catalog.py -> raiz do projeto é parents[2].
ORGAOS_CORPUS_PATH = Path(__file__).resolve().parents[2] / "data" / "config" / "orgaos_corpus.json"


_TOKEN_DE_NOME_RE = re.compile(r"[a-z0-9]+")


_VAZIAS_DE_NOME = frozenset("de do da dos das e em a o rj".split())


@dataclass(frozen=True)
class _Catalogo:
    nomes: tuple[str, ...]
    tokens: tuple[tuple[str, ...], ...]
    siglas: dict[str, str]  # sigla normalizada -> nome do órgão
    # Listas canônicas do snapshot, para o mesmo valor escrito de outro jeito
    # virar o mesmo filtro ("Volta Redonda", "empresa Cristália").
    municipios: tuple[str, ...] = ()
    fornecedores: tuple[str, ...] = ()
    indice_fornecedores: Optional[IndiceFornecedores] = None
    apelidos: Optional[dict[str, str]] = None
    palavras_objetos: Optional[dict[str, tuple[int, int]]] = None
    assinatura: str = ""


def _tokens_de_nome(texto: str) -> list[str]:
    return [t for t in _TOKEN_DE_NOME_RE.findall(_normalize(texto)) if t not in _VAZIAS_DE_NOME]


@lru_cache(maxsize=1)
def _catalogo_de_orgaos() -> Optional[_Catalogo]:
    if not ORGAOS_CORPUS_PATH.exists():
        return None
    dados = json.loads(ORGAOS_CORPUS_PATH.read_text(encoding="utf-8"))
    nomes = tuple(dados.get("nomes", []))
    return _Catalogo(
        nomes, tuple(tuple(_tokens_de_nome(n)) for n in nomes), dict(dados.get("siglas", {})),
        tuple(dados.get("municipios", ())), tuple(dados.get("fornecedores", ())),
        IndiceFornecedores(dados) if "fornecedores_identidades" in dados else None,
        dict(dados.get("apelidos_fornecedor", {})), dados.get("palavras_objetos"),
        str(dados.get("fonte_sha256", "")) + str(dados.get("fornecedores_sha256", "")),
    )
