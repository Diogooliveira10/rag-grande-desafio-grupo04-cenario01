"""A coleta de uma base: escolhe o caminho pelo tipo de acesso.

``_collect_base`` despacha para item HTTP, endpoint REST, base local, documentos do
PNCP, conjunto de recursos ou provider. Desde 2026-12-12 as partes moram em
http_item.py, rest_collect.py e providers.py (src/collection/); aqui ficam o
despacho, a base local e o conjunto de recursos. Num teste, troque
``_collect_rest_endpoint``/``_collect_http_item`` aqui para o despacho e o
conjunto de recursos, e em providers.py para as bases de provider.
"""

from __future__ import annotations

import json
from typing import Any

from src.collection import paths as coleta
from src.collection.paths import _relative_path
from src.collection.rest import _clean_url, _extension_for, _safe_component
from src.collection.selection import _VersionContext
from src.collection.storage import _base_record, _completed_item, _failed_record, _save_version_bytes
from src.collection.http_item import _collect_http_item
from src.collection.rest_collect import _collect_rest_endpoint
from src.collection.providers import _collect_pncp_documents, _collect_provider_base


def _collect_local_base(context: _VersionContext, base: dict[str, Any]) -> list[dict[str, Any]]:
    access = base.get("acesso", {})
    origin = access.get("origem") or base.get("local")
    if not origin:
        return [_failed_record(context, base, f"{base['base_id']}:local", "local", "origem local não declarada")]
    source = coleta.PROJECT_ROOT / str(origin)
    paths = sorted(source.rglob("*") if source.is_dir() else [source])
    paths = [path for path in paths if path.is_file()]
    if not paths:
        return [_failed_record(context, base, f"{base['base_id']}:local", str(source), "nenhum arquivo local encontrado")]
    output: list[dict[str, Any]] = []
    for path in paths:
        logical_id = f"{base['base_id']}:{_relative_path(path)}"
        existing = _completed_item(context, logical_id)
        if existing:
            output.append(existing)
            continue
        try:
            body = path.read_bytes()
            formato = str(base.get("formato") or path.suffix.lstrip(".")).lower()
            if formato == "jsonl" and path.suffix.lower() == ".json":
                payload = json.loads(body.decode("utf-8"))
                records = payload if isinstance(payload, list) else payload.get("data", [payload]) if isinstance(payload, dict) else [payload]
                body = b"".join(json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n" for record in records)
                extension, registros = ".jsonl", len(records)
            else:
                extension, registros = path.suffix or ".bin", 1
            saved = _save_version_bytes(context, body, str(base["base_id"]), path.stem, extension)
            output.append(_base_record(context, base, logical_id, _relative_path(path), saved, tipo=extension.lstrip("."), registros=registros))
        except Exception as exc:
            output.append(_failed_record(context, base, logical_id, _relative_path(path), f"{type(exc).__name__}: {exc}"))
    return output


def _collect_resource_set(context: _VersionContext, base: dict[str, Any]) -> list[dict[str, Any]]:
    """Coleta um conjunto pequeno e determinístico de recursos declarados."""
    access = base.get("acesso") or {}
    resources = access.get("recursos") or access.get("resources") or []
    output: list[dict[str, Any]] = []
    for index, resource in enumerate(resources, start=1):
        if isinstance(resource, str):
            resource = {"url": resource}
        if not isinstance(resource, dict) or not resource.get("url"):
            output.append(
                _failed_record(
                    context,
                    base,
                    f"{base['base_id']}:resource:{index}",
                    "resource_set",
                    "recurso sem URL declarada",
                )
            )
            continue

        url = _clean_url(str(resource["url"]))
        resource_id = _safe_component(str(resource.get("id") or f"{index:03d}"))
        kind = str(resource.get("tipo") or _extension_for("", url)).lower().lstrip(".")
        logical_id = f"{base['base_id']}:resource:{resource_id}"
        if kind == "json":
            resource_access = {
                **access,
                "endpoint": url,
                "params": resource.get("params") or {},
                "paginacao": resource.get("paginacao") or {},
            }
            resource_base = {**base, "acesso": resource_access}
            output.extend(
                _collect_rest_endpoint(
                    context,
                    resource_base,
                    resource_id,
                    url,
                )
            )
        else:
            output.append(
                _collect_http_item(
                    context,
                    base,
                    url,
                    logical_id,
                    f"{base['base_id']}_{resource_id}",
                    expected_type=kind,
                )
            )
    return output or [
        _failed_record(
            context,
            base,
            f"{base['base_id']}:resource-set",
            "resource_set",
            "nenhum recurso declarado",
        )
    ]


def _collect_base(context: _VersionContext, base: dict[str, Any]) -> list[dict[str, Any]]:
    access = base.get("acesso", {})
    kind = str(access.get("tipo", "")).lower()
    if kind == "not_configured":
        return [
            _failed_record(
                context,
                base,
                f"{base['base_id']}:not-configured",
                "not_configured",
                "coletor oficial ainda não configurado",
                "not_configured",
                status="not_configured",
            )
        ]
    if kind in {"http_pdf", "http_misto", "http_csv"}:
        urls = access.get("urls") or ([access["url"]] if access.get("url") else [])
        metadata_by_url = access.get("metadados_por_url") or {}
        records = [
            _collect_http_item(
                context,
                base,
                _clean_url(url),
                f"{base['base_id']}:url:{index}",
                f"{base['base_id']}_{index:03d}",
            )
            for index, url in enumerate(urls, start=1)
        ]
        for url, record in zip(urls, records):
            metadata = metadata_by_url.get(str(url)) or metadata_by_url.get(_clean_url(str(url)))
            if isinstance(metadata, dict) and metadata:
                record["document_metadata"] = metadata
        linked_sources = access.get("linked_sources") or []
        if linked_sources:
            provider_access = {
                **access,
                "tipo": "provider",
                "provider": "pncp",
                "sources": linked_sources,
                "resource_kinds": ["documentos_edital"],
            }
            records.extend(
                _collect_provider_base(
                    context,
                    {
                        **base,
                        "volume_alvo": len(linked_sources),
                        "acesso": provider_access,
                    },
                )
            )
        return records
    if kind in {"rest_api", "rest_api_mais_arquivo"}:
        endpoints = access.get("endpoints") or {"principal": access.get("endpoint")}
        if kind == "rest_api_mais_arquivo" and any("{" in str(endpoint) for endpoint in endpoints.values() if endpoint):
            return _collect_pncp_documents(context, base)
        output: list[dict[str, Any]] = []
        for endpoint_name, endpoint in endpoints.items():
            if endpoint:
                output.extend(_collect_rest_endpoint(context, base, str(endpoint_name), str(endpoint)))
        return output or [_failed_record(context, base, f"{base['base_id']}:rest", "rest_api", "endpoint não declarado")]
    if kind in {"resource_set", "pncp_resource_set"}:
        return _collect_resource_set(context, base)
    if kind == "provider":
        return _collect_provider_base(context, base)
    if kind in {"arquivo_local", "processamento_local"}:
        return _collect_local_base(context, base)
    return [_failed_record(context, base, f"{base['base_id']}:adapter", kind, f"tipo de acesso não suportado: {kind}")]
