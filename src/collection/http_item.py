"""Coleta de um item HTTP (PDF, CSV, HTML, JSON): pedido condicional, bytes na versão e registro.

Separado de src/collection/collect.py em 2026-12-12 sem mudar a lógica. Mora
aqui, e não em collect.py, porque a coleta REST, os provedores e as bases
simples o usam: assim os módulos importam numa só direção. Num teste, troque
``_collect_http_item`` onde mora quem o chama (collect.py ou providers.py).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.collection import paths as coleta
from src.collection.checks import source_check
from src.collection.paths import _path_from_record
from src.collection.rest import _conditional_headers, _extension_for, _safe_component
from src.collection.selection import _VersionContext
from src.collection.sources import _previous_record
from src.collection.storage import _base_record, _completed_item, _failed_record, _materialize_previous_record, _save_version_bytes, _wait_rate_limit


def _collect_http_item(
    context: _VersionContext,
    base: dict[str, Any],
    url: str,
    logical_id: str,
    filename_prefix: str,
    *,
    expected_type: str | None = None,
) -> dict[str, Any]:
    existing = _completed_item(context, logical_id)
    if existing:
        existing["unidades_logicas"] = 1
        return existing
    previous = _previous_record(context, logical_id)
    conditional_headers = _conditional_headers(previous)
    _wait_rate_limit(context, base)
    download_dir = context.staging_path / ".downloads" / _safe_component(base["base_id"])
    try:
        result = source_check.download_url(
            url,
            download_dir,
            filename_prefix,
            attempts=3,
            timeout=30.0,
            headers=conditional_headers,
            deduplicate=False,
        )
        if result.get("status") == "nao_modificado" and previous:
            previous_path = _path_from_record(previous)
            extension = previous_path.suffix if previous_path is not None else _extension_for("", url)
            saved = _materialize_previous_record(context, str(base["base_id"]), filename_prefix, previous, extension)
            if saved is not None:
                for key in ("etag", "last_modified"):
                    if result.get(key):
                        saved[key] = result[key]
                record = _base_record(context, base, logical_id, url, saved, tipo=Path(str(saved["path"])).suffix.lstrip(".") or "bin", registros=int(previous.get("registros", 0) or 0))
                record["unidades_logicas"] = 1
                return record
        if result.get("status") not in {"baixado", "reutilizado"}:
            return _failed_record(context, base, logical_id, url, str(result.get("erro") or result.get("observacao") or result.get("status")), _extension_for(str(result.get("content_type", "")), url).lstrip("."))
        source_path = Path(str(result.get("arquivo", "")))
        if not source_path.is_absolute():
            source_path = coleta.PROJECT_ROOT / source_path
        if not source_path.exists():
            return _failed_record(context, base, logical_id, url, "download sem arquivo resultante")
        extension = source_path.suffix or _extension_for(str(result.get("content_type", "")), url)
        if expected_type and extension in {"", ".bin"}:
            extension = f".{expected_type.lstrip('.') }"
        saved = _save_version_bytes(context, source_path.read_bytes(), str(base["base_id"]), filename_prefix, extension)
        if previous and previous.get("sha256") == saved.get("sha256"):
            saved["reutilizado_de"] = f"v{context.previous_version}" if context.previous_version else previous.get("path")
            saved["reuso_motivo"] = "SHA-256 idêntico"
        for key in ("etag", "last_modified", "url_final"):
            if result.get(key):
                saved[key] = result[key]
        source_path.unlink(missing_ok=True)
        record = _base_record(context, base, logical_id, url, saved, tipo=Path(str(saved["path"])).suffix.lstrip(".") or "bin")
        record["unidades_logicas"] = 1
        return record
    except Exception as exc:
        return _failed_record(context, base, logical_id, url, f"{type(exc).__name__}: {exc}")
