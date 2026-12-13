"""As fontes do corpus que a curadoria confere, e o que conta como falha.

``WEB_SOURCES`` (páginas e arquivos fixos) e ``NORMATIVE_SOURCES`` (normas),
as situações que tornam a verificação malsucedida ou parcial e a
``CheckConfig`` (ano, UF, modalidade, página, prazos) das checagens.

Separado de src/source_catalog.py em 2026-12-12 sem mudar a lógica; os nomes
continuam importáveis de lá (``src.source_catalog.X``), que é como a coleta
(src/collection/), o source_lookup e o manifest_curator os usam.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.source_checks.http import DEFAULT_ATTEMPTS, DEFAULT_TIMEOUT


WEB_SOURCES = (
    (
        "lei_14133",
        "Planalto — Lei 14.133/2021",
        "https://www.planalto.gov.br/ccivil_03/_ato2019-2022/2021/lei/l14133.htm",
        "html",
    ),
    (
        "lc_123",
        "Planalto — Lei Complementar 123/2006",
        "https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp123.htm",
        "html",
    ),
    (
        "decreto_rj_48816",
        "CGE-RJ — Decreto Estadual 48.816/2023",
        "https://www.cge.rj.gov.br/wp-content/uploads/2024/01/Decreto-no-48.816.pdf",
        "pdf",
    ),
    (
        "decreto_rj_48820",
        "CGE-RJ — Decreto Estadual 48.820/2023",
        "https://www.cge.rj.gov.br/wp-content/uploads/2024/01/Decreto-no-48.820.pdf",
        "pdf",
    ),
    (
        "redelog",
        "REDELOG RJ — legislação de licitações",
        "https://redelog.rj.gov.br/redelog/legislacao-licitacoes/",
        "html",
    ),
    (
        "cge_decretos",
        "CGE-RJ — decretos estaduais RJ",
        "https://cge.rj.gov.br/legislacao/decretos/",
        "html",
    ),
    (
        "pncp_api_docs",
        "PNCP — documentação OpenAPI v3",
        "https://pncp.gov.br/api/consulta/v3/api-docs",
        "json",
    ),
    (
        "pncp_swagger",
        "PNCP — Swagger UI",
        "https://pncp.gov.br/api/consulta/swagger-ui/index.html#/",
        "html",
    ),
    ("catmat", "CATMAT", "https://catmat.com.br/", "html"),
    (
        "gist_mcp_compras",
        "Gist — MCP Compras",
        "https://gist.github.com/Micael106/04a3e5515057ab11ea8797603682f0bd",
        "html",
    ),
    (
        "glama_mcp_compras",
        "Glama — MCP Compras PNCP PCA",
        "https://glama.ai/mcp/servers/opedrosoares/MCP_Compras/tools/compras_pncp_pca_por_classificacao_superior",
        "html",
    ),
    (
        "in_gov_lei_14133",
        "Diário Oficial da União — publicação da Lei 14.133",
        "http://pesquisa.in.gov.br/imprensa/jsp/visualiza/index.jsp?jornal=515&pagina=1&data=01/04/2021",
        "html",
    ),
    (
        "mppi_lei_14133_pdf",
        "MPPI — PDF da Lei 14.133/2021",
        "https://www.mppi.mp.br/internet/wp-content/uploads/2021/04/L14133.pdf",
        "pdf",
    ),
)


NORMATIVE_SOURCES = (
    {
        "url": "https://www.planalto.gov.br/ccivil_03/_ato2019-2022/2021/lei/l14133.htm",
        "metadata": {
            "titulo": "Lei nº 14.133/2021",
            "tipo_documento": "lei_federal",
            "numero_norma": "Lei 14.133/2021",
            "data_publicacao": "2021-04-01",
            "data_vigencia_inicio": "2021-04-01",
            "ambito": "federal",
            "fonte_oficial": "Presidência da República — Planalto",
        },
    },
    {
        "url": "https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp123.htm",
        "metadata": {
            "titulo": "Lei Complementar nº 123/2006",
            "tipo_documento": "lei_federal",
            "numero_norma": "LC 123/2006",
            "data_publicacao": "2006-12-15",
            "data_vigencia_inicio": "2006-12-15",
            "ambito": "federal",
            "fonte_oficial": "Presidência da República — Planalto",
        },
    },
    {
        "url": "https://www.cge.rj.gov.br/wp-content/uploads/2024/01/Decreto-no-48.816.pdf",
        "metadata": {
            "titulo": "Decreto Estadual nº 48.816/2023 — fase preparatória e pesquisa de preços",
            "tipo_documento": "decreto_estadual",
            "numero_norma": "Decreto 48.816/2023",
            "data_publicacao": "2023-11-25",
            "data_vigencia_inicio": "2023-11-25",
            "ambito": "Poder Executivo estadual direto, autárquico e fundacional do RJ",
            "fonte_oficial": "Controladoria Geral do Estado do Rio de Janeiro — Diário Oficial",
        },
    },
    {
        "url": "https://www.cge.rj.gov.br/wp-content/uploads/2024/01/Decreto-no-48.820.pdf",
        "metadata": {
            "titulo": "Decreto Estadual nº 48.820/2023 — contratação direta",
            "tipo_documento": "decreto_estadual",
            "numero_norma": "Decreto 48.820/2023",
            "data_publicacao": "2023-11-28",
            "data_vigencia_inicio": "2023-11-28",
            "ambito": "Poder Executivo estadual direto, autárquico e fundacional do RJ",
            "fonte_oficial": "Controladoria Geral do Estado do Rio de Janeiro — Diário Oficial",
        },
    },
)


# Falhas que devem tornar a execução não bem-sucedida.
HARD_FAILURE_STATUSES = {
    "indisponivel",
    "indisponivel_temporariamente",
    "erro_requisicao",
    "erro_http",
    "resposta_invalida",
    "resposta_truncada",
    "erro_download",
}
PARTIAL_STATUSES = {"sem_amostra", "bloqueado_por_fonte"}


@dataclass(frozen=True)
class CheckConfig:
    ano: int = 2025
    uf: str = "RJ"
    modalidade: int | None = 1
    tamanho_pagina: int = 10
    pagina: int = 1
    timeout: float = DEFAULT_TIMEOUT
    attempts: int = DEFAULT_ATTEMPTS
    classificacao_superior: str = "979"
    data_inicial: str | None = None
    data_final: str | None = None
