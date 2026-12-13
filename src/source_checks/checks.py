"""Checagens encadeadas das fontes do PNCP: amostra primeiro, detalhe depois.

``query_for_sample`` tenta recortes pequenos (quatro meses) até achar um
registro com os identificadores necessários; com a amostra, ``run_checks``
consulta o detalhe, os arquivos, as atas, o PCA e os resultados por item.
Fonte que depende de outra sem amostra sai como ``bloqueado_por_fonte``.

Separado de src/source_catalog.py em 2026-12-12 sem mudar a lógica; os nomes
continuam importáveis de lá (``src.source_catalog.X``), que é como a coleta
(src/collection/), o source_lookup e o manifest_curator os usam.
"""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timezone
from typing import Any, Callable

from src.source_checks.http import (
    empty_result,
    first_value,
    make_api_url,
    make_consulta_url,
    nested_first_value,
    records_from_payload,
    request_url,
)
from src.source_checks.sources import WEB_SOURCES, CheckConfig


# O primeiro bloco aceita CNPJ numérico e também o formato alfanumérico.
_PURCHASE_CONTROL_RE = re.compile(r"^([A-Za-z0-9]{14})-1-(\d+)/(\d{4})$")
_ATA_CONTROL_RE = re.compile(r"^([A-Za-z0-9]{14})-1-(\d+)/(\d{4})-(\d+)$")
_PCA_CONTROL_RE = re.compile(r"^([A-Za-z0-9]{14})-0-(\d+)/(\d{4})$")


def _purchase_from_control_number(value: Any) -> dict[str, str] | None:
    if value in (None, ""):
        return None
    match = _PURCHASE_CONTROL_RE.match(str(value).strip())
    if not match:
        return None
    return {"cnpj": match.group(1), "ano": match.group(3), "sequencial": match.group(2)}


def sample_purchase(publication_payload: Any) -> dict[str, str] | None:
    for record in records_from_payload(publication_payload):
        cnpj = nested_first_value(record, "cnpj", "cnpjOrgao", "orgaoEntidadeCnpj")
        year = nested_first_value(record, "anoCompra", "ano")
        sequence = nested_first_value(record, "sequencialCompra", "sequencial")

        control_number = first_value(
            record,
            "numeroControlePNCP",
            "numeroControlePncp",
            "numeroControlePNCPCompra",
            "numeroControlePncpCompra",
        )
        parsed = _purchase_from_control_number(control_number)
        if parsed:
            cnpj = cnpj or parsed["cnpj"]
            year = year or parsed["ano"]
            sequence = sequence or parsed["sequencial"]

        if cnpj and year and sequence:
            return {"cnpj": str(cnpj), "ano": str(year), "sequencial": str(sequence)}
    return None


def sample_ata(ata_payload: Any) -> dict[str, str] | None:
    for record in records_from_payload(ata_payload):
        cnpj = nested_first_value(record, "cnpj", "cnpjOrgao", "orgaoEntidadeCnpj")
        year = nested_first_value(record, "anoCompra", "ano")
        purchase = nested_first_value(record, "sequencialCompra", "sequencial")
        ata_sequence = nested_first_value(record, "sequencialAta", "seqAta")
        control_number = first_value(
            record,
            "numeroControlePNCPAta",
            "numeroControlePncpAta",
            "numeroControlePNCP",
            "numeroControlePncp",
        )
        if control_number:
            match = _ATA_CONTROL_RE.match(str(control_number).strip())
            if match:
                cnpj = cnpj or match.group(1)
                purchase = purchase or match.group(2)
                year = year or match.group(3)
                ata_sequence = ata_sequence or match.group(4)
        if cnpj and year and purchase and ata_sequence:
            return {
                "cnpj": str(cnpj),
                "ano": str(year),
                "sequencial": str(purchase),
                "seq_ata": str(ata_sequence),
            }
    return None


def sample_pca(pca_payload: Any) -> dict[str, str] | None:
    for record in records_from_payload(pca_payload):
        cnpj = nested_first_value(record, "orgaoEntidadeCnpj", "cnpj", "cnpjOrgao")
        year = nested_first_value(record, "anoPca", "ano")
        sequence = nested_first_value(record, "sequencialPca", "sequencial")
        control_number = first_value(
            record,
            "idPcaPncp",
            "numeroControlePNCPPca",
            "numeroControlePncpPca",
            "numeroControlePNCP",
            "numeroControlePncp",
        )
        if control_number:
            match = _PCA_CONTROL_RE.match(str(control_number).strip())
            if match:
                cnpj = cnpj or match.group(1)
                sequence = sequence or match.group(2)
                year = year or match.group(3)
        if cnpj and year and sequence:
            return {"cnpj": str(cnpj), "ano": str(year), "sequencial": str(sequence)}
    return None


def _month_window(year: int, month: int) -> tuple[str, str]:
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}{month:02d}01", f"{year:04d}{month:02d}{last_day:02d}"


def sample_windows(config: CheckConfig) -> list[tuple[str, str]]:
    if config.data_inicial or config.data_final:
        if not (config.data_inicial and config.data_final):
            raise ValueError("--data-inicial e --data-final devem ser usados juntos")
        return [(config.data_inicial, config.data_final)]
    # Em vez de pedir um ano inteiro só para obter uma amostra, tenta quatro meses.
    return [_month_window(config.ano, month) for month in (1, 4, 7, 10)]


def _is_available(result: dict[str, Any]) -> bool:
    return result.get("status") == "disponivel"


def _is_transient_failure(result: dict[str, Any]) -> bool:
    return result.get("status") in {"indisponivel", "indisponivel_temporariamente"}


def query_for_sample(
    path: str,
    params_factory: Callable[[str, str], dict[str, Any]],
    extractor: Callable[[Any], dict[str, str] | None],
    config: CheckConfig,
    before_request: Callable[[], None] | None = None,
) -> tuple[str, dict[str, Any], dict[str, str] | None]:
    """Tenta recortes pequenos até encontrar amostra; não insiste quando o servidor falha."""
    tested_periods: list[str] = []
    last_url = ""
    last_result: dict[str, Any] = empty_result("sem_amostra", "nenhum período foi testado")

    for start, end in sample_windows(config):
        params = params_factory(start, end)
        url = make_consulta_url(path, params)
        if before_request is not None:
            before_request()
        result = request_url(url, "json", attempts=config.attempts, timeout=config.timeout)
        tested_periods.append(f"{start}-{end}")
        result["periodos_testados"] = tested_periods.copy()
        last_url, last_result = url, result

        if not _is_available(result):
            # Em 429/5xx/timeouts, mudar datas só aumenta a carga sem testar outra coisa útil.
            return url, result, None

        sample = extractor(result.get("json"))
        if sample:
            return url, result, sample

    if _is_available(last_result):
        last_result = dict(last_result)
        last_result["observacao"] = (
            "consulta respondeu normalmente, mas não foi encontrada amostra com os "
            f"identificadores necessários nos períodos testados: {', '.join(tested_periods)}"
        )
    return last_url, last_result, None


def blocked_result(upstream_name: str, upstream: dict[str, Any]) -> dict[str, Any]:
    if _is_transient_failure(upstream):
        reason = f"não testado porque {upstream_name} está temporariamente indisponível"
    else:
        reason = f"não testado porque {upstream_name} não forneceu os identificadores necessários"
    return empty_result("bloqueado_por_fonte", reason)


def run_checks(config: CheckConfig) -> tuple[str, list[dict[str, Any]]]:
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[dict[str, Any]] = []

    publication, contracts, purchase = _check_purchases(config, results)
    for source_id, name, url, kind in WEB_SOURCES:
        results.append(_requested(source_id, name, url, config, kind))
    _check_atas(config, results)
    results.append(
        {
            "id": "emails_sinteticos",
            "nome": "Base sintética — e-mails de compras",
            "url": "não há URL pública indicada",
            **empty_result("nao_aplicavel", "fonte local/sintética; localizar a base fornecida pelo desafio"),
        }
    )
    _check_pca(config, results)

    if purchase:
        results.append(_requested(
            "resultados_itens",
            "PNCP — resultados do item 1",
            make_api_url(
                f"/v1/orgaos/{purchase['cnpj']}/compras/{purchase['ano']}/{purchase['sequencial']}/itens/1/resultados"
            ),
            config,
        ))
    else:
        dependency = publication if not _is_available(publication) else contracts
        results.append(_blocked("resultados_itens", "PNCP — resultados por item", "as consultas de contratação", dependency))

    results.append(
        {
            "id": "pipeline_agregacoes",
            "nome": "Pipeline — totais, médias e séries",
            "url": "sem API própria",
            **empty_result(
                "nao_aplicavel",
                "processamento local; disponibilidade depende da implementação do pipeline",
            ),
        }
    )
    return checked_at, results


def _requested(result_id: str, name: str, url: str, config: CheckConfig, kind: str = "json") -> dict[str, Any]:
    """Resultado de uma consulta feita agora, com o id, o nome e a URL da fonte."""
    return {
        "id": result_id,
        "nome": name,
        "url": url,
        **request_url(url, kind, attempts=config.attempts, timeout=config.timeout),
    }


def _blocked(result_id: str, name: str, upstream_name: str, upstream: dict[str, Any]) -> dict[str, Any]:
    """Fonte parametrizada que não foi consultada porque a consulta de que depende não trouxe amostra."""
    return {"id": result_id, "nome": name, "url": "parametrizada", **blocked_result(upstream_name, upstream)}


def _check_purchases(
    config: CheckConfig, results: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str] | None]:
    """Publicação, contratos e, com uma compra de amostra, o detalhe e os arquivos dela.

    Devolve (publicação, contratos, compra de amostra) para os resultados por item, consultados depois.
    """
    publication_url, publication, purchase = query_for_sample(
        "/v1/contratacoes/publicacao",
        lambda start, end: {
            "dataInicial": start,
            "dataFinal": end,
            **(
                {"codigoModalidadeContratacao": str(config.modalidade)}
                if config.modalidade is not None
                else {}
            ),
            "uf": config.uf,
            "pagina": str(config.pagina),
            "tamanhoPagina": str(config.tamanho_pagina),
        },
        sample_purchase,
        config,
    )
    results.append(
        {
            "id": "contratacoes_publicacao",
            "nome": "PNCP — contratações/publicação",
            "url": publication_url,
            **publication,
        }
    )

    # Contratos é uma fonte independente. Consulta só um mês para checar disponibilidade.
    first_start, first_end = sample_windows(config)[0]
    contracts_url = make_consulta_url(
        "/v1/contratos",
        {
            "dataInicial": first_start,
            "dataFinal": first_end,
            "pagina": str(config.pagina),
            "tamanhoPagina": str(config.tamanho_pagina),
        },
    )
    contracts = request_url(contracts_url, "json", attempts=config.attempts, timeout=config.timeout)
    results.append({"id": "contratos", "nome": "PNCP — contratos", "url": contracts_url, **contracts})

    # Se publicação não encontrou compra, alguns payloads de contrato trazem o controle da compra.
    if purchase is None and _is_available(contracts):
        purchase = sample_purchase(contracts.get("json"))

    if purchase:
        purchase_path = f"/v1/orgaos/{purchase['cnpj']}/compras/{purchase['ano']}/{purchase['sequencial']}"
        results.append(_requested(
            "detalhe_contratacao", "PNCP — detalhe da contratação encontrada", make_api_url(purchase_path), config
        ))
        results.append(_requested(
            "arquivos_edital", "PNCP — arquivos/editais da contratação", make_api_url(purchase_path + "/arquivos"), config
        ))
    else:
        dependency = publication if not _is_available(publication) else contracts
        results.extend(
            [
                _blocked("detalhe_contratacao", "PNCP — detalhe da contratação encontrada",
                         "as consultas de contratação", dependency),
                _blocked("arquivos_edital", "PNCP — arquivos/editais da contratação",
                         "as consultas de contratação", dependency),
            ]
        )
    return publication, contracts, purchase


def _check_atas(config: CheckConfig, results: list[dict[str, Any]]) -> None:
    """Atas e, com uma ata de amostra, os arquivos dela."""
    ata_url, atas, ata = query_for_sample(
        "/v1/atas",
        lambda start, end: {
            "dataInicial": start,
            "dataFinal": end,
            "pagina": str(config.pagina),
            "tamanhoPagina": str(config.tamanho_pagina),
        },
        sample_ata,
        config,
    )
    results.append({"id": "atas", "nome": "PNCP — atas", "url": ata_url, **atas})

    if ata:
        results.append(_requested(
            "arquivos_atas",
            "PNCP — arquivos das atas",
            make_api_url(
                f"/v1/orgaos/{ata['cnpj']}/compras/{ata['ano']}/{ata['sequencial']}/atas/{ata['seq_ata']}/arquivos"
            ),
            config,
        ))
    else:
        results.append(_blocked("arquivos_atas", "PNCP — arquivos das atas", "a consulta de atas", atas))


def _check_pca(config: CheckConfig, results: list[dict[str, Any]]) -> None:
    """Consulta de PCA e, com um plano de amostra, o consolidado e os itens dele."""
    pca_params: dict[str, Any] = {
        "anoPca": str(config.ano),
        "pagina": str(config.pagina),
        "tamanhoPagina": str(config.tamanho_pagina),
    }
    pca_params["codigoClassificacaoSuperior"] = config.classificacao_superior

    pca_url = make_consulta_url("/v1/pca", pca_params)
    pca = request_url(pca_url, "json", attempts=config.attempts, timeout=config.timeout)
    results.append({"id": "pca_consulta", "nome": "PNCP — consulta de PCA", "url": pca_url, **pca})
    pca_sample = sample_pca(pca.get("json")) if _is_available(pca) else None

    if pca_sample:
        pca_base = make_api_url(f"/v1/orgaos/{pca_sample['cnpj']}/pca/{pca_sample['ano']}")
        results.append(_requested("pca_consolidado", "PNCP — PCA consolidado por órgão", pca_base + "/consolidado", config))
        results.append(_requested(
            "pca_itens", "PNCP — itens do PCA", pca_base + f"/{pca_sample['sequencial']}/itens/contratacao", config
        ))
    else:
        results.extend(
            [
                _blocked("pca_consolidado", "PNCP — PCA consolidado por órgão", "a consulta de PCA", pca),
                _blocked("pca_itens", "PNCP — itens do PCA", "a consulta de PCA", pca),
            ]
        )
