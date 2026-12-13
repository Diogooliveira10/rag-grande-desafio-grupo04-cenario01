"""Coleta pelos provedores: descoberta de fontes, checkpoint da descoberta, documentos do PNCP.

``_collect_provider_base`` resolve as fontes de uma base de provider (declaradas ou
descobertas por população) e ``_ProviderSourceCollector`` baixa os artefatos de
cada uma. Separado de src/collection/collect.py em 2026-12-12 sem mudar a lógica.
Num teste, troque ``get_provider``, ``_checkpoint_write``, ``_collect_rest_endpoint``
e ``_collect_http_item`` aqui, onde as funções de provedor os procuram.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src.providers import get_provider
from src.providers.base import SourceRef
from src.collection.checkpoint import _checkpoint_write, _record_pncp_discovery_page
from src.collection.checks import _file_urls, _run_checks_for_types, iter_candidates, source_check
from src.collection.paths import _path_from_record
from src.collection.rest import _clean_url, _safe_component
from src.collection.selection import _VersionContext, _discovery_configs_compatible, _pncp_discovery_config, _set_selection, _validate_census_configuration
from src.collection.sources import _document_metadata_by_url, _normalized_ascii, _population_query, _provider_populations, _resumable_sources, _resumed_records
from src.collection.storage import _base_record, _failed_record, _save_version_bytes, _wait_rate_limit
from src.collection.http_item import _collect_http_item
from src.collection.rest_collect import _collect_rest_endpoint


def _collect_pncp_documents(context: _VersionContext, base: dict[str, Any]) -> list[dict[str, Any]]:
    """Descobre e baixa documentos PNCP até cumprir o alvo declarado.

    A descoberta usa páginas sucessivas da API. O limite é controlado pelo
    manifesto para evitar que uma fonte indisponível provoque uma coleta
    infinita. Cada URL é baixada no mesmo contexto de checkpoint da versão.
    """
    params = (base.get("acesso") or {}).get("params") or {}
    year, page_size, target, max_pages = _limites_da_descoberta_pncp(params, base)

    output: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    page = 1
    while page <= max_pages:
        _wait_rate_limit(context, base)
        config = source_check.CheckConfig(
            ano=year,
            uf=str(params.get("uf", "RJ")).upper(),
            modalidade=params.get("codigoModalidadeContratacao"),
            tamanho_pagina=page_size,
            pagina=page,
            timeout=30.0,
            attempts=3,
            data_inicial=params.get("dataInicial"),
            data_final=params.get("dataFinal"),
        )
        _, results = _run_checks_for_types(
            config,
            ("pdf",),
            before_request=lambda: _wait_rate_limit(context, base),
        )
        candidates = [candidate for candidate in iter_candidates(results) if candidate.folder == "pncp"]
        new_candidates = [candidate for candidate in candidates if candidate.url not in seen_urls]
        for candidate in new_candidates:
            seen_urls.add(candidate.url)
            output.append(
                _collect_http_item(
                    context,
                    base,
                    candidate.url,
                    f"{base['base_id']}:{candidate.candidate_id}",
                    candidate.filename_prefix,
                )
            )
            if _pdfs_baixados(output) >= target:
                return output
        if not new_candidates:
            break
        page += 1

    pdf_successes = _pdfs_baixados(output)
    if not output:
        return [_failed_record(context, base, f"{base['base_id']}:discovery", "PNCP", "nenhum arquivo PNCP foi descoberto")]
    if pdf_successes < target:
        output.append(
            _failed_record(
                context,
                base,
                f"{base['base_id']}:target",
                "PNCP",
                f"alvo de {target} PDFs não atingido; somente {pdf_successes} foram coletados",
                "pdf",
            )
        )
    return output


def _limites_da_descoberta_pncp(params: dict[str, Any], base: dict[str, Any]) -> tuple[int, int, int, int]:
    """Ano, tamanho da página, alvo de PDFs e máximo de páginas; valor inválido no manifesto volta ao padrão."""
    try:
        year = int(params.get("ano", 2025))
        page_size = max(1, int(params.get("tamanhoPagina", 10)))
        target = max(1, int(base.get("volume_alvo", 1)))
    except (TypeError, ValueError):
        year, page_size, target = 2025, 10, 1

    try:
        max_pages = max(
            1,
            int(params.get("maxPaginas", (target + page_size - 1) // page_size + 2)),
        )
    except (TypeError, ValueError):
        max_pages = (target + page_size - 1) // page_size + 2
    return year, page_size, target, max_pages


def _pdfs_baixados(output: list[dict[str, Any]]) -> int:
    return sum(1 for record in output if record.get("status") == "ok" and record.get("tipo") == "pdf")


def _attach_discovery_checkpoint(
    context: _VersionContext,
    base: dict[str, Any],
    population: dict[str, Any],
    query: dict[str, Any],
    verified_unit_scopes: list[dict[str, Any]],
    *,
    discovery_only: bool,
    max_pages: int | None,
) -> dict[str, Any]:
    """Liga a consulta ao estado da descoberta no checkpoint, que registra cada página; devolve o estado."""
    resource_name = str(query["resource_type"]).casefold()
    resource_key = str(
        population.get("discovery_key")
        or (
            "contratacao_publicacao_rj"
            if resource_name in {"contratacao", "contratação"}
            else (
                "contrato_assinado_rj_unidades"
                if resource_name in {"contrato_assinado", "contrato_pncp"}
                else resource_name
            )
        )
    )
    discovery_populations = context.discovery.setdefault(str(base["base_id"]), {})
    discovery_state = discovery_populations.setdefault(resource_key, {})
    discovery_config = _pncp_discovery_config(base, population)
    if verified_unit_scopes:
        discovery_config["verified_unit_scopes"] = verified_unit_scopes
    existing_config = discovery_state.get("config")
    if existing_config is not None and not _discovery_configs_compatible(
        existing_config, discovery_config
    ):
        raise RuntimeError(
            f"discovery {base['base_id']}/{resource_key} incompatível com os parâmetros atuais"
        )
    discovery_state["config"] = discovery_config
    discovery_state["total_contratos_elegiveis"] = len(
        discovery_state.get("eligible_sources") or {}
    )
    _checkpoint_write(context)
    query["discovery_state"] = discovery_state
    if discovery_only:
        query["discovery_only"] = True
        query["max_pages"] = max_pages
    if population.get("verify_discovered_units"):
        query["verify_discovered_units"] = True
    query["on_discovery_page"] = lambda report, base_id=str(base["base_id"]), key=resource_key: _record_pncp_discovery_page(
        context, base_id, key, report
    )
    return discovery_state


def _verify_population_units(
    context: _VersionContext,
    base: dict[str, Any],
    access: dict[str, Any],
    provider: Any,
    discovery_state: dict[str, Any],
) -> None:
    """Confere no cadastro oficial as unidades dos órgãos descobertos, gravando cada órgão no checkpoint."""
    verifier = getattr(provider, "verify_discovered_units", None)
    if not callable(verifier):
        raise RuntimeError("provider não oferece verificação oficial das unidades do órgão")
    unit_state = context.discovery.setdefault(str(base["base_id"]), {}).setdefault(
        "unidades_orgaos_rj", {}
    )
    unit_state["cnpjs_derivados"] = list(discovery_state.get("cnpjs_derivados") or [])
    unit_state["unidades_observadas_por_cnpj"] = dict(
        discovery_state.get("unidades_observadas_por_cnpj") or {}
    )
    unit_state.setdefault("verificacoes_orgaos", {})

    def _save_unit_verification(cnpj: str, result: dict[str, Any]) -> None:
        unit_state.setdefault("verificacoes_orgaos", {})[cnpj] = result
        _checkpoint_write(context)

    verifier(
        unit_state,
        on_organization_verified=_save_unit_verification,
        rate_limit_seg=access.get("rate_limit_seg", 0),
    )
    _checkpoint_write(context)


def _discover_provider_sources(
    context: _VersionContext,
    base: dict[str, Any],
    access: dict[str, Any],
    provider: Any,
    populations: list[dict[str, Any]],
    target: int,
    *,
    discovery_only: bool,
    max_pages: int | None,
) -> list[Any] | None:
    """Candidatos de todas as populações; None quando só a descoberta foi pedida (para após a primeira)."""
    candidates: list[Any] = []
    for population in populations:
        _wait_rate_limit(context, base)
        query, verified_unit_scopes = _population_query(context, base, access, population, target)
        checkpoint_discovery = bool(population.get("censo_nacional")) or bool(
            population.get("discovery_checkpoint")
        )
        if checkpoint_discovery:
            discovery_state = _attach_discovery_checkpoint(
                context, base, population, query, verified_unit_scopes,
                discovery_only=discovery_only, max_pages=max_pages,
            )
        candidates.extend(provider.search(query))
        if checkpoint_discovery:
            if query.get("verify_discovered_units"):
                _verify_population_units(context, base, access, provider, discovery_state)
            discovery_state["total_contratos_elegiveis"] = len(discovery_state.get("eligible_sources") or {})
            _checkpoint_write(context)
        if discovery_only:
            return None
    return candidates


def _collect_provider_base(
    context: _VersionContext,
    base: dict[str, Any],
    *,
    discovery_only: bool = False,
    max_pages: int | None = None,
) -> list[dict[str, Any]]:
    """Materializa referências explícitas usando o mesmo provider da curadoria."""
    access = base.get("acesso") or {}
    provider_name = str(access.get("provider") or "").strip()
    if not provider_name:
        return [_failed_record(context, base, f"{base['base_id']}:provider", "provider", "provider não declarado")]

    provider = get_provider(provider_name)
    _descartar_itens_com_falha(context, base)
    target = int(base.get("volume_alvo") or 1)
    populations = _provider_populations(access, target)
    censo_mode = any(bool(population.get("censo")) for population in populations)
    if censo_mode:
        _validate_census_configuration(provider, access, populations)
    sources, resumed_source_ids = _resumable_sources(
        context, base, access, populations, target, discovery_only=discovery_only
    )
    candidates: list[Any] = []
    discovered = False
    if not sources:
        found = _discover_provider_sources(
            context, base, access, provider, populations, target,
            discovery_only=discovery_only, max_pages=max_pages,
        )
        if found is None:
            return []
        candidates = found
        sources = [candidate.source_ref.to_dict() for candidate in candidates]
        discovered = True
        if not sources:
            return [
                _failed_record(
                    context,
                    base,
                    f"{base['base_id']}:provider:search",
                    provider_name,
                    "nenhuma SourceRef encontrada",
                )
            ]

    preserve_explicit_sources = bool(access.get("preserve_explicit_sources"))
    if not censo_mode and not preserve_explicit_sources:
        sources = sources[:target]
    if discovered or str(base["base_id"]) not in getattr(context, "selection", {}):
        _set_selection(context, str(base["base_id"]), sources)
        _checkpoint_write(context)

    if resumed_source_ids:
        cached_records, sources = _resumed_records(context, base, sources, resumed_source_ids)
        if cached_records is not None:
            return cached_records

    collector = _ProviderSourceCollector(context, base, access, provider, provider_name, candidates)
    return _coletar_fontes(context, base, collector, sources, provider_name,
                           acusar_alvo=discovered and not censo_mode, target=target)


def _descartar_itens_com_falha(context: _VersionContext, base: dict[str, Any]) -> None:
    """Itens desta base que não terminaram ``ok`` saem do contexto, para serem tentados de novo."""
    for logical_id, item in list(context.items.items()):
        if item.get("base_id") == base.get("base_id") and item.get("status") != "ok":
            context.items.pop(logical_id, None)


def _coletar_fontes(context: _VersionContext, base: dict[str, Any], collector: Any, sources: list[Any],
                    provider_name: str, *, acusar_alvo: bool, target: int) -> list[dict[str, Any]]:
    """Coleta cada fonte; a falha de uma vira registro e não interrompe as demais.

    Com ``acusar_alvo``, registra também quando as fontes não chegam ao alvo.
    """
    for index, source_value in enumerate(sources, start=1):
        try:
            collector.collect(index, source_value)
        except Exception as exc:
            collector.output.append(
                _failed_record(
                    context,
                    base,
                    f"{base['base_id']}:provider:{index}",
                    provider_name,
                    f"{type(exc).__name__}: {exc}",
                )
            )
    if acusar_alvo and len(sources) < target:
        collector.output.append(
            _failed_record(
                context,
                base,
                f"{base['base_id']}:provider:alvo",
                provider_name,
                f"alvo de {target} unidades não atingido; somente {len(sources)} encontradas",
            )
        )
    return collector.output


@dataclass
class _ProviderSourceCollector:
    """Coleta os artefatos de cada fonte de uma base de provider, sem repetir URL nem artefato relacionado."""

    context: _VersionContext
    base: dict[str, Any]
    access: dict[str, Any]
    provider: Any
    provider_name: str
    candidates: list[Any]
    output: list[dict[str, Any]] = field(default_factory=list)
    seen_artifact_urls: set[str] = field(default_factory=set)
    seen_download_urls: set[str] = field(default_factory=set)
    seen_related_artifact_ids: set[str] = field(default_factory=set)
    fallback_state: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self.fallback_request = getattr(self.provider, "request_agregada_fallback", None)
        if self.base.get("base_id") == "pca_agregado" and self.provider_name.casefold() == "pncp":
            self.fallback_state = {"consecutive_transport_failures": 0, "circuit_open": False}

    def _keep(self, record: dict[str, Any]) -> None:
        self.context.items[record["logical_id"]] = record
        _checkpoint_write(self.context)
        self.output.append(record)

    def _fallback_options(self, metadata: dict[str, Any]) -> dict[str, Any]:
        """Fallback do Compras.gov.br para o artefato, quando a base usa e o artefato declara um."""
        fallback = metadata.get("comprasgov_fallback")
        if self.fallback_state is None or not callable(self.fallback_request) or not isinstance(fallback, dict):
            return {}
        fallback_request = self.fallback_request
        return {
            "fallback_factory": lambda fallback=fallback: fallback_request(fallback),
            "fallback_state": self.fallback_state,
        }

    def _related_base(self, resource_kind: str) -> dict[str, Any] | None:
        """Base declarada em ``artefatos_relacionados`` para o tipo de recurso; None se não houver."""
        related_base_id = str(
            (self.access.get("artefatos_relacionados") or {}).get(resource_kind) or ""
        )
        related_base = next(
            (
                candidate_base
                for candidate_base in self.context.manifest.get("bases", [])
                if str(candidate_base.get("base_id") or "") == related_base_id
            ),
            None,
        ) if related_base_id else None
        if related_base_id and related_base is None:
            raise ValueError(
                f"base relacionada {related_base_id!r} não declarada no manifesto"
            )
        return related_base

    def _endpoint_base(self, artifact_base: dict[str, Any], url: str, metadata: dict[str, Any]) -> dict[str, Any]:
        return {
            **artifact_base,
            # A seleção limita a busca de unidades lógicas; no detalhe,
            # cada artefato já representa uma única unidade resolvida.
            "selecao": {},
            "acesso": {
                **self.access,
                "endpoint": url,
                "params": metadata.get("params") or {},
                "paginacao": metadata.get("paginacao") or {},
            },
        }

    def collect(self, index: int, source_value: dict[str, Any]) -> None:
        source_ref = SourceRef.from_dict(
            {**source_value, "provider": source_value.get("provider", self.provider_name)}
        )
        candidate = next(
            (item for item in self.candidates if item.source_ref.stable_id == source_ref.stable_id),
            None,
        )
        if (
            candidate is not None
            and source_ref.resource_type.casefold() in {"contratacao", "contratação"}
            and candidate.metadata
        ):
            self._publication(source_ref, candidate)
            return
        resolved = self.provider.resolve(source_ref)
        for artifact in self.provider.list_artifacts(resolved):
            if artifact.url in self.seen_artifact_urls:
                continue
            self.seen_artifact_urls.add(artifact.url)
            self._artifact(index, source_ref, artifact)

    def _publication(self, source_ref: SourceRef, candidate: Any) -> None:
        """A compra publicada vem pronta na busca: o próprio registro da publicação vira o artefato."""
        payload = {
            key: value for key, value in candidate.metadata.items() if not str(key).startswith("_")
        }
        body = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        saved = _save_version_bytes(
            self.context,
            body,
            str(self.base["base_id"]),
            f"{_safe_component(source_ref.stable_id)}_publication",
            ".json",
        )
        logical_id = f"{self.base['base_id']}:{source_ref.stable_id}:publication"
        record = _base_record(
            self.context,
            self.base,
            logical_id,
            str(candidate.metadata.get("_source_url") or source_ref.stable_id),
            saved,
            tipo="json",
            registros=1,
        )
        record["source_ref"] = source_ref.to_dict()
        record["artifact_id"] = f"{source_ref.stable_id}:publication"
        record["provider"] = self.provider_name
        record["unidades_logicas"] = 0
        record["resource_kind"] = "contratacao_publicada"
        self._keep(record)

    def _artifact(self, index: int, source_ref: SourceRef, artifact: Any) -> None:
        resource_kind = str(artifact.metadata.get("resource_kind") or "")
        allowed_resource_kinds = {
            str(value) for value in self.access.get("resource_kinds", [])
        }
        if allowed_resource_kinds and resource_kind not in allowed_resource_kinds:
            return
        artifact_base = self._related_base(resource_kind) or self.base
        logical_id = f"{artifact_base['base_id']}:{artifact.artifact_id}"
        if artifact.artifact_type.casefold() == "json":
            records = _collect_rest_endpoint(
                self.context,
                self._endpoint_base(artifact_base, artifact.url, artifact.metadata),
                _safe_component(artifact.artifact_id),
                artifact.url,
                **self._fallback_options(artifact.metadata),
            )
        else:
            records = [
                _collect_http_item(
                    self.context,
                    artifact_base,
                    artifact.url,
                    logical_id,
                    Path(artifact.filename).stem if artifact.filename else f"{self.base['base_id']}_{index:03d}",
                    expected_type=artifact.artifact_type,
                )
            ]
        for record in records:
            record["source_ref"] = source_ref.to_dict()
            record["artifact_id"] = artifact.artifact_id
            record["provider"] = self.provider_name
            resource_kind = artifact.metadata.get("resource_kind") or source_ref.resource_type
            logical_unit = bool(artifact.metadata.get("logical_unit", True))
            if self.base.get("base_id") == "pca_agregado" and resource_kind == "contrato":
                # O contrato é contexto/proveniência para as estatísticas; a
                # unidade lógica da base agregada continua sendo o PCA.
                logical_unit = False
            record["unidades_logicas"] = int(logical_unit)
            record["resource_kind"] = resource_kind
            self._keep(record)
        if resource_kind.startswith("documentos_"):
            self._attachments(index, source_ref, artifact, resource_kind, records)
        related_factory = {
            "itens": getattr(self.provider, "related_result_artifacts", None),
            "atas_compra": getattr(self.provider, "related_ata_artifacts", None),
        }.get(resource_kind)
        if callable(related_factory):
            self._related(source_ref, artifact, artifact_base, related_factory, records)

    def _attachments(
        self, index: int, source_ref: SourceRef, artifact: Any, resource_kind: str, records: list[dict[str, Any]]
    ) -> None:
        """Arquivos anunciados nas listagens de documentos, filtrados pelos termos do edital quando houver."""
        document_base = self._related_base(resource_kind)
        for listing_record in records:
            listing_path = _path_from_record(listing_record)
            if listing_path is None or not listing_path.exists():
                continue
            try:
                listing_payload = json.loads(listing_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            document_filter = (
                self.access.get("documentos_edital_filtro")
                if resource_kind == "documentos_edital"
                else None
            ) or {}
            filter_terms = [
                _normalized_ascii(str(term).casefold())
                for term in document_filter.get("termos", [])
                if str(term).strip()
            ]
            filter_fields = document_filter.get("campos") or [
                "titulo",
                "tipoDocumentoNome",
            ]
            document_metadata_by_url = _document_metadata_by_url(listing_payload, filter_terms, filter_fields)
            for file_index, file_url in _file_urls({"status": "disponivel", "json": listing_payload}):
                if filter_terms and file_url not in document_metadata_by_url:
                    continue
                if file_url in self.seen_download_urls:
                    continue
                self.seen_download_urls.add(file_url)
                self.seen_artifact_urls.add(file_url)
                file_id = f"{artifact.artifact_id}:arquivo:{file_index}"
                destination_base = document_base or self.base
                file_record = _collect_http_item(
                    self.context,
                    destination_base,
                    file_url,
                    f"{destination_base['base_id']}:{_safe_component(file_id)}",
                    f"{_safe_component(resource_kind)}_{index:04d}_{file_index:04d}",
                )
                file_record["source_ref"] = source_ref.to_dict()
                file_record["artifact_id"] = file_id
                file_record["provider"] = self.provider_name
                file_record["resource_kind"] = "documento_anexo"
                file_record["document_metadata"] = document_metadata_by_url.get(file_url, {})
                file_record["unidades_logicas"] = 1 if document_base else 0
                self._keep(file_record)

    def _related(
        self,
        source_ref: SourceRef,
        artifact: Any,
        artifact_base: dict[str, Any],
        related_factory: Callable[..., Any],
        records: list[dict[str, Any]],
    ) -> None:
        """Artefatos derivados do conteúdo (resultados dos itens, atas da compra), uma vez cada."""
        for item_record in records:
            item_path = _path_from_record(item_record)
            if item_path is None or not item_path.exists():
                continue
            try:
                item_payload = json.loads(item_path.read_text(encoding="utf-8"))
                related_artifacts = related_factory(source_ref, item_payload)
            except Exception as exc:
                self.output.append(
                    _failed_record(
                        self.context,
                        self.base,
                        f"{self.base['base_id']}:{artifact.artifact_id}:relacionados",
                        artifact.url,
                        f"{type(exc).__name__}: {exc}",
                        "json",
                    )
                )
                continue
            for related in related_artifacts:
                if related.artifact_id in self.seen_related_artifact_ids:
                    continue
                self.seen_related_artifact_ids.add(related.artifact_id)
                self._related_artifact(source_ref, artifact_base, related)

    def _related_artifact(self, source_ref: SourceRef, artifact_base: dict[str, Any], related: Any) -> None:
        related_base = self._endpoint_base(artifact_base, related.url, related.metadata)
        fallback_options = self._fallback_options(related.metadata)
        if related.artifact_type.casefold() in {"pdf", "html", "csv", "binary"}:
            related_records = [
                _collect_http_item(
                    self.context,
                    related_base,
                    _clean_url(related.url),
                    f"{self.base['base_id']}:{_safe_component(related.artifact_id)}",
                    _safe_component(related.filename or related.artifact_id),
                    expected_type=related.artifact_type,
                )
            ]
        else:
            related_records = _collect_rest_endpoint(
                self.context,
                related_base,
                _safe_component(related.artifact_id),
                related.url,
                **fallback_options,
            )
        for related_record in related_records:
            related_source_ref = related.source_ref or source_ref
            related_record["source_ref"] = related_source_ref.to_dict()
            related_record["artifact_id"] = related.artifact_id
            related_record["provider"] = self.provider_name
            related_record["unidades_logicas"] = int(
                bool(related.metadata.get("logical_unit"))
            )
            related_record["resource_kind"] = related.metadata.get("resource_kind")
            if related.metadata.get("titulo") or related.metadata.get("tipo_documento"):
                related_record["document_metadata"] = {
                    "titulo": related.metadata.get("titulo"),
                    "tipo_documento": related.metadata.get("tipo_documento"),
                }
            if related.metadata.get("acquisition_backend"):
                related_record["acquisition_backend"] = related.metadata[
                    "acquisition_backend"
                ]
            self._keep(related_record)
