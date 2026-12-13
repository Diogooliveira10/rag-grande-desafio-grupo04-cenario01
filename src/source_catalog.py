r"""Curadoria e consultas auxiliares das fontes do corpus.

A interface pública usa subcomandos: ``discover``, ``lookup``, ``propose``,
``review``, ``manifest-diff`` e ``apply``. A coleta oficial pertence ao
``fetch_corpus``; este módulo não deve gravar arquivos em ``data/raw``.

Desde 2026-12-12 este módulo é a fachada: aqui ficam os artefatos da
verificação (downloads, JSON, a tabela em sources.md), o ``main`` e os
reexports. As partes moram em src/source_checks/: ``sources`` (as fontes e o
que conta como falha), ``http`` (URLs do PNCP, requisição, leitura do payload)
e ``checks`` (amostras e checagens encadeadas). A coleta (src/collection/), o
source_lookup e o manifest_curator continuam usando ``src.source_catalog.X``.
Num teste, troque ``request_url``/``make_consulta_url``/``make_api_url`` onde
mora a função que os chama: na fachada para a coleta e o source_lookup, em
``src.source_checks.checks`` para as checagens; ``download_url`` fica aqui.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from .artifact_downloader import ArtifactDownloader
except ImportError:  # permite executar o módulo diretamente
    from artifact_downloader import ArtifactDownloader
    # As partes (src.source_checks) se importam pelo pacote src: a raiz do
    # projeto entra no caminho quando o arquivo roda sozinho.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.source_checks.checks import (  # noqa: F401  (reexportados)
    _ATA_CONTROL_RE,
    _PCA_CONTROL_RE,
    _PURCHASE_CONTROL_RE,
    _blocked,
    _check_atas,
    _check_pca,
    _check_purchases,
    _is_available,
    _is_transient_failure,
    _month_window,
    _purchase_from_control_number,
    _requested,
    blocked_result,
    query_for_sample,
    run_checks,
    sample_ata,
    sample_pca,
    sample_purchase,
    sample_windows,
)
from src.source_checks.http import (  # noqa: F401  (reexportados)
    DEFAULT_ATTEMPTS,
    DEFAULT_TIMEOUT,
    PNCP_API_BASE,
    PNCP_CLIENT,
    PNCP_CONSULTA_BASE,
    PNCP_HOST,
    PREVIEW_LIMIT,
    READ_LIMIT,
    RETRYABLE_HTTP,
    USER_AGENT,
    _normalize_api_date,
    bounded_preview,
    empty_result,
    first_value,
    make_api_url,
    make_consulta_url,
    nested_first_value,
    records_from_payload,
    request_url,
)
from src.source_checks.sources import (  # noqa: F401  (reexportados)
    HARD_FAILURE_STATUSES,
    NORMATIVE_SOURCES,
    PARTIAL_STATUSES,
    WEB_SOURCES,
    CheckConfig,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CATALOG_OUTPUT_DIR = PROJECT_ROOT / "data" / "source_catalog"
MARKDOWN_PATH = CATALOG_OUTPUT_DIR / "sources.md"
JSON_PREFIX = "resultados_fontes_cenario01"
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = CATALOG_OUTPUT_DIR / "raw"
OUTPUT_DIR = CATALOG_OUTPUT_DIR / "runs"
DOWNLOAD_LIMIT = 30 * 1024 * 1024


ARTIFACT_DOWNLOADER = ArtifactDownloader(
    root=PROJECT_ROOT,
    output_dir=RAW_DIR,
    download_limit=DOWNLOAD_LIMIT,
    retryable_http=frozenset(RETRYABLE_HTTP),
)


def run_timestamp(checked_at: str) -> str:
    return datetime.fromisoformat(checked_at).strftime("%Y-%m-%d_%H-%M-%SZ")


def run_output_dir(checked_at: str) -> Path:
    output_dir = OUTPUT_DIR / run_timestamp(checked_at)
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def download_url(
    url: str,
    destination_dir: Path,
    filename_prefix: str,
    *,
    attempts: int = DEFAULT_ATTEMPTS,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
    deduplicate: bool = True,
) -> dict[str, Any]:
    """Compatibilidade para o CLI; a implementação fica em ArtifactDownloader."""
    return ARTIFACT_DOWNLOADER.download_url(
        url,
        destination_dir,
        filename_prefix,
        attempts=attempts,
        timeout=timeout,
        headers=headers,
        deduplicate=deduplicate,
    )


def find_result(results: list[dict[str, Any]], result_id: str) -> dict[str, Any] | None:
    return next((result for result in results if result.get("id") == result_id), None)


def first_file_url(result: dict[str, Any] | None) -> str | None:
    if not result or not _is_available(result):
        return None
    for record in records_from_payload(result.get("json")):
        for key in ("url", "uri", "location"):
            value = record.get(key)
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                return value
    return None


def save_json_artifacts(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Persiste respostas JSON e listas JSONL no repositório deduplicado."""
    artifacts: list[dict[str, Any]] = []
    for result in results:
        payload = result.get("json")
        if payload is None:
            continue
        source_id = str(result.get("id") or "fonte")
        common = {
            "http_status": result.get("http_status"),
            "tentativas": result.get("tentativas", 0),
            "content_type": "application/json",
            "url": result.get("url"),
        }

        json_body = json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
        saved = ARTIFACT_DOWNLOADER.save_bytes(
            json_body,
            RAW_DIR / "arquivos" / "json",
            f"raw_{source_id}",
            ".json",
        )
        artifacts.append(
            {
                "id": f"arquivo_json_{source_id}",
                "nome": f"JSON bruto — {result.get('nome', source_id)}",
                **common,
                **saved,
            }
        )

        records = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(records, list) or not records:
            continue
        jsonl_body = b"".join(
            json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"
            for record in records
        )
        saved_jsonl = ARTIFACT_DOWNLOADER.save_bytes(
            jsonl_body,
            RAW_DIR / "arquivos" / "jsonl",
            f"records_{source_id}",
            ".jsonl",
        )
        artifacts.append(
            {
                "id": f"arquivo_jsonl_{source_id}",
                "nome": f"JSONL — registros de {result.get('nome', source_id)}",
                **common,
                "content_type": "application/x-ndjson",
                **saved_jsonl,
            }
        )
    return artifacts


def download_artifacts(
    checked_at: str,
    results: list[dict[str, Any]],
    config: CheckConfig,
) -> list[dict[str, Any]]:
    """Baixa fontes e persiste respostas JSON/JSONL sem duplicação."""
    downloads: list[dict[str, Any]] = []
    for source_id, name, url, kind in WEB_SOURCES:
        source = find_result(results, source_id)
        if source and _is_available(source):
            folder = (
                "pdf"
                if kind == "pdf"
                else "jsonl"
                if kind == "jsonl"
                else "json"
                if kind == "json"
                else "html"
            )
            downloaded = download_url(
                url,
                RAW_DIR / "arquivos" / folder,
                source_id,
                attempts=config.attempts,
                timeout=config.timeout,
            )
        else:
            downloaded = {
                "status": "bloqueado_por_fonte",
                "http_status": None,
                "tentativas": 0,
                "url": url,
                "observacao": f"download não tentado porque {name} não ficou disponível",
            }
        downloads.append({"id": f"download_{source_id}", "nome": f"Download — {name}", **downloaded})

    for result_id, name, filename_prefix in (
        ("arquivos_edital", "PNCP — primeiro arquivo de edital", "edital"),
        ("arquivos_atas", "PNCP — primeiro arquivo de ata", "ata"),
    ):
        source = find_result(results, result_id)
        file_url = first_file_url(source)
        if file_url:
            downloaded = download_url(
                file_url,
                RAW_DIR / "arquivos" / "pncp",
                filename_prefix,
                attempts=config.attempts,
                timeout=config.timeout,
            )
        else:
            downloaded = {
                "status": "bloqueado_por_fonte",
                "http_status": None,
                "tentativas": 0,
                "url": "parametrizada",
                "observacao": f"download não tentado porque {name} não forneceu uma URL de arquivo",
            }
        downloads.append({"id": f"download_{result_id}", "nome": f"Download — {name}", **downloaded})
    downloads.extend(save_json_artifacts(results))
    return downloads


def format_cell(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ")


def update_markdown(
    checked_at: str,
    results: list[dict[str, Any]],
    downloads: list[dict[str, Any]] | None = None,
) -> None:
    current = MARKDOWN_PATH.read_text(encoding="utf-8") if MARKDOWN_PATH.exists() else ""
    marker = "## Resultados da última verificação"
    prefix = current.split(marker, 1)[0].rstrip()
    rows = [
        "## Resultados da última verificação",
        "",
        f"Última execução: `{checked_at}`.",
        "",
        "| Fonte/teste | Disponibilidade | HTTP | Tentativas | Content-Type | URL testada | Observação |",
        "| --- | --- | ---: | ---: | --- | --- | --- |",
    ]
    for result in results:
        observation = result.get("observacao") or result.get("erro") or result.get("previa", "")
        rows.append(
            "| "
            + " | ".join(
                [
                    format_cell(result["nome"]),
                    format_cell(result["status"]),
                    format_cell(result.get("http_status") or "—"),
                    format_cell(result.get("tentativas", "—")),
                    format_cell(result.get("content_type") or "—"),
                    format_cell(result["url"]),
                    format_cell(observation),
                ]
            )
            + " |"
        )
    rows.extend(
        [
            "",
            "Estados principais: `disponivel` = resposta válida; `indisponivel_temporariamente` = 429/5xx após retries; `erro_requisicao` = 4xx não transitório; `bloqueado_por_fonte` = endpoint encadeado não pôde ser testado; `nao_aplicavel` = fonte local; `indisponivel` = falha de rede/timeout.",
            "",
            "Esta tabela é histórica; use `py -m src.source_catalog lookup pncp` para novas consultas.",
            "",
        ]
    )
    if downloads is not None:
        rows.extend(
            [
                "",
                "## Arquivos baixados",
                "",
                "| Arquivo | Status | HTTP | Tentativas | Content-Type | Caminho local | Observação |",
                "| --- | --- | ---: | ---: | --- | --- | --- |",
            ]
        )
        for download in downloads:
            observation = download.get("observacao") or download.get("erro") or ""
            rows.append(
                "| "
                + " | ".join(
                    [
                        format_cell(download["nome"]),
                        format_cell(download.get("status")),
                        format_cell(download.get("http_status") or "—"),
                        format_cell(download.get("tentativas", "—")),
                        format_cell(download.get("content_type") or "—"),
                        format_cell(download.get("arquivo") or "—"),
                        format_cell(observation),
                    ]
                )
                + " |"
            )
    content = (prefix + "\n\n" if prefix else "") + "\n".join(rows)
    MARKDOWN_PATH.write_text(content, encoding="utf-8")


def save_json(
    checked_at: str,
    results: list[dict[str, Any]],
    downloads: list[dict[str, Any]] | None = None,
) -> Path:
    summary = [{key: value for key, value in result.items() if key != "json"} for result in results]
    timestamp = run_timestamp(checked_at)
    json_path = run_output_dir(checked_at) / f"{JSON_PREFIX}_{timestamp}.json"
    summary_downloads = [
        {key: value for key, value in download.items() if key != "json"}
        for download in (downloads or [])
    ]
    json_path.write_text(
        json.dumps(
            {"verificado_em": checked_at, "resultados": summary, "downloads": summary_downloads},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return json_path


def _validate_yyyymmdd(value: str) -> str:
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError as error:
        raise argparse.ArgumentTypeError("use o formato YYYYMMDD, por exemplo 20250131") from error
    return value


def _exit_code(results: list[dict[str, Any]]) -> int:
    statuses = {str(result.get("status")) for result in results}
    if statuses & HARD_FAILURE_STATUSES:
        return 1
    if statuses & PARTIAL_STATUSES:
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada compatível; a CLI pública é a interface de curadoria."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        from .manifest_curator import main as curator_main
    except ImportError:
        from manifest_curator import main as curator_main
    if not arguments or arguments[0] in {
        "-h",
        "--help",
        "discover",
        "lookup",
        "propose",
        "normative-proposal",
        "review",
        "manifest-diff",
        "apply",
    }:
        return curator_main(arguments)
    print(
        "A interface antiga foi removida. Use um subcomando: discover, lookup, "
        "propose, normative-proposal, review, manifest-diff ou apply.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
