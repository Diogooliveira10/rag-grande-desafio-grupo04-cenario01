"""Coleta REST: endpoints paginados, seleção aleatória de páginas e cada página salva.

As funções de baixo nível (URL, cabeçalhos condicionais, paginação) continuam em
src/collection/rest.py. Separado de src/collection/collect.py em 2026-12-12 sem
mudar a lógica. Num teste, troque ``_collect_rest_endpoint`` onde mora quem o
chama: collect.py (bases REST e conjuntos de recursos) ou providers.py.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from src.collection.checkpoint import _checkpoint_write
from src.collection.checks import source_check
from src.collection.rest import _annotate_saved_page, _build_request_url, _clean_url, _payload_records, _payload_with_records, _request_rest_page, _rest_pagination, _selection_key, _selection_limit
from src.collection.selection import _VersionContext
from src.collection.sources import _previous_record
from src.collection.storage import _base_record, _completed_item, _failed_record, _materialize_previous_record, _save_version_bytes, _wait_rate_limit


def _collect_selected_rest_endpoint(
    context: _VersionContext,
    base: dict[str, Any],
    endpoint_name: str,
    endpoint: str,
    limit: int,
) -> list[dict[str, Any]]:
    """Coleta páginas completas e persiste somente a seleção canônica."""
    endpoint = _clean_url(endpoint)
    all_records, last_payload, falha = _ler_paginas_da_selecao(context, base, endpoint_name, endpoint)
    if falha is not None:
        return [falha]
    return _gravar_selecao(context, base, endpoint_name, endpoint, limit, all_records, last_payload)


def _paginacao_da_selecao(access: dict[str, Any], params: dict[str, Any]) -> tuple[str, int]:
    """Campo e tamanho da página declarados no acesso (padrão: ``pagina``, 50)."""
    pagination = access.get("paginacao") or {
        "campo": "pagina",
        "tamanho": params.get("tamanhoPagina", 50),
    }
    page_field = str(pagination.get("campo") or "pagina")
    page_size = max(
        1,
        int(
            pagination.get("tamanho")
            or params.get("tamanhoPagina")
            or access.get("tamanho_pagina")
            or 50
        ),
    )
    return page_field, page_size


def _ler_paginas_da_selecao(
    context: _VersionContext, base: dict[str, Any], endpoint_name: str, endpoint: str,
) -> tuple[list[Any], Any, dict[str, Any] | None]:
    """Lê as páginas até a última incompleta, repetida ou ``max_paginas``.

    Devolve os registros lidos, o último payload e, se uma página veio sem
    JSON, o registro da falha (aí a seleção não é gravada).
    """
    access = base.get("acesso", {})
    params = dict(access.get("params") or {})
    page_field, page_size = _paginacao_da_selecao(access, params)
    max_pages = max(1, int((base.get("selecao") or {}).get("max_paginas") or 100))
    all_records: list[Any] = []
    seen_pages: set[str] = set()
    last_payload: Any = {"data": []}
    for page in range(1, max_pages + 1):
        request_params = dict(params)
        request_params[page_field] = page
        url = _build_request_url(endpoint, request_params)
        response = source_check.request_url(url, "json", attempts=3, timeout=30.0)
        payload = response.get("json")
        if payload is None:
            return all_records, last_payload, _failed_record(
                context,
                base,
                f"{base['base_id']}:{endpoint_name}:selecao",
                url,
                str(response.get("erro") or response.get("status") or "resposta JSON ausente"),
                "json",
            )
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        if digest in seen_pages:
            break
        seen_pages.add(digest)
        last_payload = payload
        records = _payload_records(payload)
        all_records.extend(records)
        if not records or len(records) < page_size:
            break
    return all_records, last_payload, None


def _gravar_selecao(
    context: _VersionContext, base: dict[str, Any], endpoint_name: str, endpoint: str, limit: int,
    all_records: list[Any], last_payload: Any,
) -> list[dict[str, Any]]:
    """Grava os ``limit`` primeiros registros pela chave canônica; avisa se o alvo não foi atingido."""
    unique = {_selection_key(record, base): record for record in all_records}
    selected = [unique[key] for key in sorted(unique)[:limit]]
    selected_payload = _payload_with_records(last_payload, selected)
    saved = _save_version_bytes(
        context,
        json.dumps(selected_payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
        str(base["base_id"]),
        f"{endpoint_name}_selecionado",
        ".json",
    )
    logical_id = f"{base['base_id']}:{endpoint_name}:selecionado"
    record = _base_record(
        context,
        base,
        logical_id,
        endpoint,
        saved,
        tipo="json",
        registros=len(selected),
    )
    record["selecao"] = {
        "limite": limit,
        "observados": len(all_records),
        "deduplicados": len(unique),
    }
    _checkpoint_write(context)
    output = [record]
    if len(selected) < limit:
        output.append(
            _failed_record(
                context,
                base,
                f"{base['base_id']}:{endpoint_name}:alvo",
                endpoint,
                f"alvo de {limit} registros não atingido; somente {len(selected)} selecionados",
                "json",
            )
        )
    return output


def _unmodified_page_record(
    context: _VersionContext,
    base: dict[str, Any],
    logical_id: str,
    url: str,
    filename_prefix: str,
    previous: dict[str, Any],
    response: dict[str, Any],
) -> dict[str, Any] | None:
    """Página que o servidor disse não ter mudado (304): o arquivo anterior vira o desta versão."""
    saved = _materialize_previous_record(context, str(base["base_id"]), filename_prefix, previous, ".json")
    if saved is None:
        return None
    saved["registros"] = int(previous.get("registros", 0) or 0)
    for key in ("etag", "last_modified"):
        if response.get(key):
            saved[key] = response[key]
    return _base_record(context, base, logical_id, url, saved, tipo="json", registros=int(previous.get("registros", 0) or 0))


def _rest_page_failure(
    context: _VersionContext,
    base: dict[str, Any],
    logical_id: str,
    url: str,
    reason: str,
    fallback_attempted: bool,
    fallback_trigger: str,
) -> dict[str, Any]:
    """Falha da página; quando o fallback foi tentado, fica registrada no checkpoint com o motivo."""
    failure = _failed_record(context, base, logical_id, url, reason, "json")
    if fallback_attempted:
        failure["fallback_backend"] = "compras_dados_abertos"
        failure["fallback_trigger"] = fallback_trigger
        context.items[logical_id] = failure
        _checkpoint_write(context)
    return failure


def _collect_rest_endpoint(
    context: _VersionContext,
    base: dict[str, Any],
    endpoint_name: str,
    endpoint: str,
    *,
    fallback_factory: Callable[[], dict[str, Any]] | None = None,
    fallback_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    endpoint = _clean_url(endpoint)
    if "{" in endpoint or "}" in endpoint:
        return [_failed_record(context, base, f"{base['base_id']}:{endpoint_name}:template", endpoint, "endpoint possui placeholders e precisa de adapter de descoberta PNCP", "json")]
    selection_limit = _selection_limit(base)
    if selection_limit is not None:
        return _collect_selected_rest_endpoint(context, base, endpoint_name, endpoint, selection_limit)
    access = base.get("acesso", {})
    params = dict(access.get("params") or {})
    page_field, page_size, size_field, page = _rest_pagination(access, params)
    output: list[dict[str, Any]] = []
    seen_pages: set[str] = set()
    while True:
        request_params = dict(params)
        if page_field:
            request_params[page_field] = page
        url = _build_request_url(endpoint, request_params)
        logical_id = f"{base['base_id']}:{endpoint_name}:pagina={page}"
        existing = _completed_item(context, logical_id)
        if existing:
            output.append(existing)
            if not page_field or int(existing.get("registros", 0) or 0) < page_size:
                break
            page += 1
            continue
        previous = _previous_record(context, logical_id)
        if previous and previous.get("origem") != url:
            previous = None
        _wait_rate_limit(context, base)
        try:
            response, fallback_used, fallback_attempted, fallback_trigger = _request_rest_page(
                url, previous, fallback_factory, fallback_state
            )
            unmodified = (
                _unmodified_page_record(context, base, logical_id, url, f"{endpoint_name}_pagina_{page}", previous, response)
                if response.get("status") == "nao_modificado" and previous
                else None
            )
            if unmodified is not None:
                output.append(unmodified)
                if not page_field or int(previous.get("registros", 0) or 0) < page_size:
                    break
                page += 1
                continue
            payload = response.get("json")
            if payload is None:
                if response.get("status") == "disponivel" and response.get("http_status") == 204:
                    payload = []
                else:
                    reason = _motivo_sem_json(response)
                    if (
                        page_field
                        and size_field
                        and page_size > 1
                        and "limite local" in str(reason).casefold()
                    ):
                        page_size = max(1, page_size // 2)
                        params[size_field] = page_size
                        continue
                    output.append(_rest_page_failure(context, base, logical_id, url, str(reason), fallback_attempted, fallback_trigger))
                    break
            record, records = _salvar_pagina(
                context, base, endpoint_name, page, logical_id, url, payload, seen_pages,
                previous, response, fallback_used, fallback_trigger,
            )
            output.append(record)
            if records is None:
                break  # página repetida: a enumeração para aqui
            if fallback_used or not page_field or not records or len(records) < page_size:
                break
            page += 1
        except Exception as exc:
            output.append(_failed_record(context, base, logical_id, url, f"{type(exc).__name__}: {exc}", "json"))
            break
    return output


def _motivo_sem_json(response: dict[str, Any]) -> str:
    """Por que a página não trouxe JSON: o erro, a observação ou o status e o HTTP."""
    return (
        response.get("erro")
        or response.get("observacao")
        or f"resposta JSON ausente (status={response.get('status')}, HTTP={response.get('http_status')})"
    )


def _salvar_pagina(
    context: _VersionContext, base: dict[str, Any], endpoint_name: str, page: int, logical_id: str, url: str,
    payload: Any, seen_pages: set[str], previous: dict[str, Any] | None, response: dict[str, Any],
    fallback_used: bool, fallback_trigger: Any,
) -> tuple[dict[str, Any], list[Any] | None]:
    """Grava a página e devolve o registro e os registros lidos dela.

    Página idêntica a uma já vista (mesmo SHA-256) não é gravada: volta o
    registro de falha e ``None``, e quem pagina para a enumeração.
    """
    body = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    page_digest = hashlib.sha256(body).hexdigest()
    if page_digest in seen_pages:
        return _failed_record(
            context,
            base,
            f"{base['base_id']}:{endpoint_name}:pagina={page}:duplicada",
            url,
            "página repetida durante paginação; enumeração interrompida",
            "json",
        ), None
    seen_pages.add(page_digest)
    saved = _save_version_bytes(context, body, str(base["base_id"]), f"{endpoint_name}_pagina_{page}", ".json")
    _annotate_saved_page(context, saved, previous, response, fallback_used, fallback_trigger)
    records = _payload_records(payload)
    return _base_record(context, base, logical_id, url, saved, tipo="json", registros=len(records)), records
