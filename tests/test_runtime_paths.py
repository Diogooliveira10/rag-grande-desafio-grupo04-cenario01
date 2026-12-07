"""Caminhos de estado lidos na hora do uso, e não na importação (2026-11-29).

Log do pipeline, histórico, base SQLite e os dois caches saem da configuração
(``src/settings.py``), cada um com sua variável de ambiente. Assim, um script
de comparação aponta tudo para uma pasta temporária só pelo ambiente; em
30/10, um script gravou 1.082 registros no log de produção porque a pasta era
fixada quando o módulo era importado.
"""

from pathlib import Path

import config
from src import history_store, obs, query_analysis, structured_db
from src.retrieval import query_embedding
from src.settings import carregar

RAIZ = Path("/projeto")


def test_sem_variaveis_os_caminhos_de_estado_ficam_onde_sempre_ficaram():
    c = carregar({}, RAIZ).caminhos
    assert c.pipeline_logs_dir == RAIZ / "logs" / "pipeline"
    assert c.history_db == RAIZ / "data" / "app_state" / "historico.sqlite"
    assert c.sqlite_path == RAIZ / "data" / "structured" / "base_estruturada.sqlite"
    assert c.analysis_cache_file == RAIZ / "data" / "runs" / "query-analysis-cache.jsonl"
    assert c.query_cache_file == RAIZ / "data" / "embeddings" / "query_cache.jsonl"


def test_variaveis_trocam_os_caminhos_relativos_a_raiz_ou_absolutos(tmp_path):
    c = carregar({"PIPELINE_LOGS_DIR": ".tmp/logs", "HISTORY_DB": str(tmp_path / "h.sqlite"),
                  "SQLITE_PATH": "outra/base.sqlite", "ANALYSIS_CACHE_FILE": "a.jsonl",
                  "QUERY_CACHE_FILE": str(tmp_path / "q.jsonl")}, RAIZ).caminhos
    assert c.pipeline_logs_dir == RAIZ / ".tmp" / "logs"
    assert c.history_db == tmp_path / "h.sqlite"
    assert c.sqlite_path == RAIZ / "outra" / "base.sqlite"
    assert c.analysis_cache_file == RAIZ / "a.jsonl"
    assert c.query_cache_file == tmp_path / "q.jsonl"


def test_logger_sem_pasta_fixada_segue_a_configuracao_a_cada_uso(tmp_path, monkeypatch):
    logger = obs.PipelineLogger(None, retention_days=None)
    monkeypatch.setattr(config, "PIPELINE_LOGS_DIR", tmp_path / "a")
    monkeypatch.setattr(config, "LOG_RETENTION_DAYS", 7)
    assert logger.logs_dir == tmp_path / "a" and logger.retention_days == 7
    monkeypatch.setattr(config, "PIPELINE_LOGS_DIR", tmp_path / "b")
    assert logger.log_path().parent == tmp_path / "b"

    logger.logs_dir = tmp_path / "fixada"  # como os testes fazem com o default_logger
    assert logger.logs_dir == tmp_path / "fixada"


def test_historico_sem_caminho_segue_a_configuracao(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HISTORY_DB", tmp_path / "historico.sqlite")
    monkeypatch.setattr(config, "HISTORY_RETENTION_DAYS", 5)
    store = history_store.HistoricoStore()
    assert store.caminho() == tmp_path / "historico.sqlite" and store.retencao() == 5
    store.registrar_consulta(query_id="q1", run_id="r1", query="pergunta", top_k=5, resposta={"answer": "ok"})
    assert (tmp_path / "historico.sqlite").exists()


def test_caches_sem_valor_fixado_seguem_a_configuracao(tmp_path, monkeypatch):
    from src.analysis import llm_analysis
    monkeypatch.setattr(llm_analysis, "ANALYSIS_CACHE", None)
    monkeypatch.setattr(query_embedding, "QUERY_CACHE_PATH", None)
    monkeypatch.setattr(config, "ANALYSIS_CACHE_FILE", tmp_path / "a.jsonl")
    monkeypatch.setattr(config, "QUERY_CACHE_FILE", tmp_path / "q.jsonl")
    assert query_analysis.arquivo_do_cache() == tmp_path / "a.jsonl"
    assert query_embedding.arquivo_do_cache() == tmp_path / "q.jsonl"


def test_banco_sem_caminho_usa_o_sqlite_da_configuracao(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SQLITE_PATH", tmp_path / "base.sqlite")
    assert structured_db.Banco().sqlite_path == tmp_path / "base.sqlite"


def test_repr_do_banco_nao_mostra_usuario_nem_senha():
    banco = structured_db.Banco(url="postgresql://usuario:SENHA123@host.exemplo:5432/base")
    assert "SENHA123" not in repr(banco) and "usuario" not in repr(banco)
    assert repr(banco) == "Banco(postgres://host.exemplo:5432)"
    assert "SENHA123" not in str(banco)
