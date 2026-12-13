"""URLs do PNCP, requisição com novas tentativas e leitura do payload.

``make_consulta_url``/``make_api_url`` montam as URLs da API de consulta e da
de recursos; ``request_url`` faz a requisição pelo ``PncpClient`` (novas
tentativas em 408/425/429/5xx, leitura limitada); ``records_from_payload`` e
``nested_first_value`` acham os registros e os campos nas respostas.

Separado de src/source_catalog.py em 2026-12-12 sem mudar a lógica; os nomes
continuam importáveis de lá (``src.source_catalog.X``), que é como a coleta
(src/collection/), o source_lookup e o manifest_curator os usam.
Quem troca ``request_url``, ``make_consulta_url`` ou ``make_api_url`` num
teste troca onde mora a função que os chama: as checagens de
``src.source_checks.checks`` os procuram lá; a coleta, pela fachada.
"""

from __future__ import annotations

import re
from typing import Any

from src.pncp_client import PncpClient


PNCP_HOST = "https://pncp.gov.br"
PNCP_CONSULTA_BASE = PNCP_HOST + "/api/consulta"
PNCP_API_BASE = PNCP_HOST + "/api/pncp"


USER_AGENT = "Mozilla/5.0 (compatible; rag-grande-desafio-cenario01-source-check/2.0)"
READ_LIMIT = 2 * 1024 * 1024
PREVIEW_LIMIT = 240
DEFAULT_TIMEOUT = 30.0
DEFAULT_ATTEMPTS = 3
RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}


PNCP_CLIENT = PncpClient(
    host=PNCP_HOST,
    user_agent=USER_AGENT,
    read_limit=READ_LIMIT,
    retryable_http=frozenset(RETRYABLE_HTTP),
)


def _normalize_api_date(value: Any) -> Any:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value.replace("-", "")
    return value


def make_consulta_url(path: str, params: dict[str, Any]) -> str:
    """Monta URL da API pública de consultas (/api/consulta)."""
    date_fields = {"dataInicial", "dataFinal", "dataInicio", "dataFim"}
    normalized = {
        key: _normalize_api_date(value) if key in date_fields else value
        for key, value in params.items()
    }
    return PNCP_CLIENT.consulta_url(path, normalized)


def make_api_url(path: str) -> str:
    """Monta URL da API PNCP de recurso identificado (/api/pncp)."""
    return PNCP_CLIENT.api_url(path)


def bounded_preview(body: bytes, content_type: str) -> str:
    text = body[:PREVIEW_LIMIT].decode("utf-8", errors="replace")
    text = re.sub(r"\s+", " ", text).strip()
    if len(body) > PREVIEW_LIMIT:
        text += "…"
    if "html" not in content_type.lower() and "json" not in content_type.lower():
        return f"{len(body)} bytes binários"
    return text


def request_url(
    url: str,
    kind: str,
    *,
    attempts: int = DEFAULT_ATTEMPTS,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compatibilidade para o CLI; a implementação fica em PncpClient."""
    return PNCP_CLIENT.request_url(url, kind, attempts=attempts, timeout=timeout, headers=headers)


def empty_result(status: str, observacao: str) -> dict[str, Any]:
    return {
        "status": status,
        "http_status": None,
        "content_type": "",
        "bytes_lidos": 0,
        "url_final": "",
        "previa": "",
        "observacao": observacao,
        "tentativas": 0,
    }


def records_from_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "items", "content", "resultado", "resultados", "results"):
            records = records_from_payload(payload.get(key))
            if records:
                return records
    return []


def first_value(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if record.get(key) not in (None, ""):
            return record[key]
    return None


def nested_first_value(record: dict[str, Any], *keys: str) -> Any:
    value = first_value(record, *keys)
    if value is not None:
        return value
    for nested_key in ("orgaoEntidade", "unidadeOrgao", "compra", "contratacao", "ata", "pca"):
        nested = record.get(nested_key)
        if isinstance(nested, dict):
            value = first_value(nested, *keys)
            if value is not None:
                return value
    return None
