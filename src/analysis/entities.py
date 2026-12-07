"""Órgão, município, fornecedor e CNPJ citados na pergunta.

Reconhece as entidades pelo catálogo do corpus (data/config/orgaos_corpus.json,
gerado por ``gerar_catalogo_de_orgaos``) e pelo texto: "Prefeitura de Maricá",
"SEEDUC", "empresa Cristália", "CNPJ 33.663.683/0001-16". Devolve o nome
canônico e o trecho que o citou, para sair dos termos do objeto.

Movido de src/query_analysis.py em 2026-10-24 sem mudar a lógica; os nomes
continuam importáveis de lá.

Desde 2026-12-07, este módulo é a fachada; cada entidade mora no seu:
- ``catalog``: o catálogo do corpus e as palavras comuns aos nomes
  (normalização, palavras que não são nome);
- ``municipalities``: o município citado e os municípios do RJ;
- ``organs``: o órgão, pelo nome a partir do gatilho ou pela sigla;
- ``supplier_names``: o fornecedor, sem confundir nome com assunto.
Aqui ficam o que usa as três partes juntas (``gerar_catalogo_de_orgaos``, que
grava o catálogo) e o CNPJ, que não depende do catálogo. Os nomes continuam
importáveis daqui, menos os dois que os testes trocam: ``ORGAOS_CORPUS_PATH``
(troque em ``src.analysis.catalog``) e ``_palavras_dos_objetos`` (troque em
``src.analysis.supplier_names``, onde ``_extrair_fornecedor`` a usa). Assim,
uma troca feita aqui falha em vez de não valer.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from src.analysis import catalog, supplier_names
from src.analysis.catalog import (  # noqa: F401  (reexportados)
    _FIM_DO_NOME_DO_ORGAO,
    _NAO_SAO_NOME,
    _PALAVRAS_FUNCIONAIS,
    _PONTUACAO,
    _TOKEN_DE_NOME_RE,
    _VAZIAS_DE_NOME,
    _VERBOS_COMUNS_DEPOIS_DO_NOME,
    _Catalogo,
    _catalogo_de_orgaos,
    _normalize,
    _tokens_de_nome,
)
from src.analysis.municipalities import (  # noqa: F401  (reexportados)
    _COMECOS_DE_NOME_COMPOSTO,
    _ESCOPO_ESTADUAL,
    _INTRODUTORES_DE_NOME,
    _MARCADOR_DE_CIDADE,
    _MUNICIPIOS_RJ,
    _NOME_DUPLICADO_ESTADO_CIDADE,
    _em_escopo_estadual,
    _estender_para_tras,
    _extrair_municipio,
    _municipio_em,
    _orgao_do_municipio,
    _sem_marcador_de_cidade,
)
from src.analysis.organs import (  # noqa: F401  (reexportados)
    _CONTINUA_SEM_CATALOGO,
    _GATILHOS_FORTES,
    _GATILHOS_ORGAO,
    _GATILHO_EXIGE,
    _LeitorDeOrgao,
    _NAO_E_ORGAO,
    _PALAVRA_CONECTORA,
    _QUALIFICADORES_DE_ORGAO,
    _SIGLAS_DE_ORGAO,
    _SINONIMOS_DE_ORGAO,
    _extrair_orgao,
    _nome_a_partir_do_gatilho,
    _nome_sem_catalogo,
    _orgao_do_catalogo,
    _sem_pista_de_maiuscula,
    _sigla_de_orgao,
    _token_casa,
)
from src.analysis.supplier_names import (  # noqa: F401  (reexportados)
    _APELIDOS_DE_FORNECEDOR,
    _APELIDOS_SO_COM_MAIUSCULA,
    _ARTIGOS_ANTES_DE_NOME,
    _GATILHOS_DE_FORNECEDOR,
    _GENERICAS_DE_FORNECEDOR,
    _PARCELA_MINIMA_DO_PROPRIO_FORNECEDOR,
    _escrito_como_nome_proprio,
    _extrair_fornecedor,
    _fornecedor_por_apelido,
    _nome_curto_de_fornecedor,
    _parece_assunto_de_contrato,
    _parte_de_orgao_citado,
    _valor_do_catalogo,
)
from src.analysis.suppliers import compor_fornecedores
from src.domain.values_and_periods import Span


_SIGLA_NO_NOME_RE = re.compile(r"(?:^|\s-\s)([A-Z]{2,12})(?:/[A-Z]{2})?(?=\s-\s|\s*$)|^([A-Z]{3,12})\s-\s")


def gerar_catalogo_de_orgaos(destino: Path = catalog.ORGAOS_CORPUS_PATH, *, banco: Any = None) -> dict[str, Any]:
    """Grava o catálogo de órgãos, municípios e fornecedores da base SQL.

    As listas antigas (``nomes``/``siglas``) continuam com o mesmo formato; as
    novas (``municipios``/``fornecedores``) são derivadas do snapshot e trazem
    ``versao``/``fonte_sha256`` para o cache de análise ser invalidado quando a
    base mudar. Só valores não vazios entram.
    """
    from datetime import datetime, timezone

    from src import structured_db

    banco = banco if banco is not None else structured_db.garantir_banco()
    nomes: set[str] = set()
    for tabela in ("contratacoes", "pca_planos"):
        for coluna in ("orgao_nome", "unidade_nome"):
            for linha in banco.consultar(f"SELECT DISTINCT {coluna} AS nome FROM {tabela} WHERE {coluna} IS NOT NULL"):
                nome = " ".join(str(linha["nome"]).split())
                if nome:
                    nomes.add(nome)
    siglas: dict[str, str] = {}
    for nome in sorted(nomes):
        if " " not in nome:
            continue  # nome de uma palavra só ("GERAL") não traz sigla
        for achado in _SIGLA_NO_NOME_RE.finditer(nome):
            sigla = _normalize(achado.group(1) or achado.group(2))
            if sigla not in ("rj", "pr") and sigla not in siglas:
                siglas[sigla] = nome
    # Municípios e fornecedores vêm da mesma base, já normalizados de espaço,
    # preservando a caixa original do valor (o SQL compara por igualdade).
    def _distintos(coluna: str) -> list[str]:
        valores = {" ".join(str(linha["v"]).split())
                   for linha in banco.consultar(
                       f"SELECT DISTINCT {coluna} AS v FROM contratacoes WHERE {coluna} IS NOT NULL")}
        return sorted(v for v in valores if v)

    municipios = _distintos("municipio")
    fornecedores = _distintos("fornecedor")
    # Hash do conteúdo que define os valores: muda o snapshot, muda o hash, e
    # quem guarda cache de análise consegue descartar a versão antiga.
    resumo = hashlib.sha256(
        json.dumps({"nomes": sorted(nomes), "municipios": municipios, "fornecedores": fornecedores},
                   ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    identidades = compor_fornecedores(
        banco, _GENERICAS_DE_FORNECEDOR | _NAO_SAO_NOME | _VERBOS_COMUNS_DEPOIS_DO_NOME,
        sorted(nomes), municipios,
    )
    dados = {
        **identidades,
        "fornecedores_sha256": hashlib.sha256(json.dumps(
            identidades, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fonte": "nomes de órgão e unidade, municípios e fornecedores da base SQL (src/structured_db.py) do corpus",
        "versao": 3,
        "fonte_sha256": resumo,
        "nomes": sorted(nomes),
        "siglas": dict(sorted(siglas.items())),
        "municipios": municipios,
        "fornecedores": fornecedores,
    }
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _catalogo_de_orgaos.cache_clear()
    supplier_names._palavras_dos_objetos.cache_clear()
    return dados


# CNPJ com ou sem pontuação. Os 14 dígitos no começo de um número de controle
# do PNCP ("00394429000100-2-001108/2024") não são CNPJ citado: ficam de fora
# pelo "-" depois deles.
_CNPJ_RE = re.compile(
    r"(?:\bcnpjs?\s*(?:n[o.]?\s*|:\s*)?)?"
    r"(?<![\d./-])(\d{2})\.?(\d{3})\.?(\d{3})/?(\d{4})-?(\d{2})(?![\d/-])"
)


def _extrair_cnpjs(texto: str) -> tuple[list[str], list[Span]]:
    """CNPJs citados (só dígitos, sem repetição) e os trechos onde aparecem."""
    cnpjs, trechos = [], []
    for match in _CNPJ_RE.finditer(texto):
        digitos = "".join(match.groups())
        if digitos not in cnpjs:
            cnpjs.append(digitos)
        trechos.append(match.span())
    return cnpjs, trechos
