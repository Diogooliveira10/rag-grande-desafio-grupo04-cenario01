"""Tipos de consulta como lista de regras avaliadas em ordem (src/sql_query/detection.py).

Desde 2026-12-07, ``_tipo_da_pergunta`` só percorre ``_TIPOS_DE_CONSULTA`` e
``_consulta_de_um_registro`` só percorre ``_CONSULTAS_DE_UM_REGISTRO``: um tipo
novo é uma regra e uma linha na lista, sem mexer nas outras (o "O" do SOLID).
"""

from __future__ import annotations

import pytest

from src import structured_db
from src.schema import Natureza, QueryFilters
from src.sql_query import detection
from src.sql_query.detection import _Pergunta, _TipoDeConsulta, _ler_pergunta, _tipo_da_pergunta, detectar_consulta

ESTRUTURADA = {Natureza.ESTRUTURADA}


def _pergunta(texto: str, *, bases=ESTRUTURADA, tabela="contratacoes", unitario=False) -> _Pergunta:
    return _ler_pergunta(structured_db.normalizar(texto), set(bases), tabela, unitario)


@pytest.mark.parametrize("texto,regra,tipo", [
    ("Quais são os contratos de merenda?", "_pede_preco_unitario", "listagem"),
    ("Quais órgãos e o total gasto em 2025?", "_pede_total_dos_orgaos", "agrupamento"),
    ("Como evoluiu o valor ao longo de 2025?", "_pede_evolucao", "evolucao"),
    ("Total de contratos por órgão", "_pede_agrupamento", "agrupamento"),
    ("Quais modalidades foram usadas?", "_pede_modalidades", "agrupamento"),
    ("Fornecedores com três ou mais contratos", "_pede_minimo_de_contratos", "agrupamento"),
    ("Quem pagou mais caro pela merenda?", "_pede_comparacao", "estatistica"),
    ("Os cinco maiores contratos de 2025", "_pede_ranking", "ranking"),
    ("Qual a mediana dos contratos de obras?", "_pede_estatistica", "estatistica"),
    ("Quais órgãos contrataram manutenção de computadores?", "_pede_listagem", "listagem"),
])
def test_cada_regra_reconhece_o_seu_caso_e_decide_o_tipo(texto, regra, tipo):
    pergunta = _pergunta(texto, unitario=regra == "_pede_preco_unitario")
    primeira = next(t for t in detection._TIPOS_DE_CONSULTA if t.reconhecer(pergunta))
    assert primeira.reconhecer.__name__ == regra
    assert _tipo_da_pergunta(pergunta) == tipo


def test_a_ordem_da_lista_decide_quando_duas_regras_casam():
    # "maiores" casa ranking e estatística; ranking vem antes e decide.
    pergunta = _pergunta("Os cinco maiores contratos de 2025")
    assert detection._pede_ranking(pergunta) and detection._pede_estatistica(pergunta)
    assert _tipo_da_pergunta(pergunta) == "ranking"


def test_sem_regra_que_reconheca_a_pergunta_nao_e_conta():
    assert _tipo_da_pergunta(_pergunta("O que diz a lei sobre dispensa de licitação?")) is None


def test_tipo_novo_entra_so_com_uma_linha_na_lista(monkeypatch):
    def pede_auditoria(p: _Pergunta) -> bool:
        return "auditoria" in p.texto

    monkeypatch.setattr(detection, "_TIPOS_DE_CONSULTA",
                        (_TipoDeConsulta("ranking", pede_auditoria), *detection._TIPOS_DE_CONSULTA))
    consulta = detectar_consulta("Contratos para auditoria em 2025", QueryFilters(ano=2025), [Natureza.ESTRUTURADA])
    assert consulta is not None and consulta.tipo == "ranking"


def test_pedidos_de_um_registro_sao_tentados_em_ordem():
    assert [f.__name__ for f in detection._CONSULTAS_DE_UM_REGISTRO] == [
        "_consulta_pelo_identificador_pncp", "_consulta_do_cnpj_do_fornecedor"]
    consulta = detectar_consulta("Qual o CNPJ do fornecedor?",
                                 QueryFilters(filtros_analiticos={"fornecedor": "CRISTALIA LTDA"}),
                                 [Natureza.ESTRUTURADA])
    assert consulta is not None and consulta.tipo == "cnpj_fornecedor"
