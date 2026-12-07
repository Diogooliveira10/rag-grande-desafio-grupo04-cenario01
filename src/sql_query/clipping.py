"""O recorte da consulta SQL: valores resolvidos no banco, cabeçalho e condições da evidência.

Antes de rodar, ``_resolver_valores`` troca os termos de modalidade e de órgão
pelos valores do banco que casam. Depois, ``_cabecalho`` descreve a origem e os
filtros aplicados, e ``_preencher_recorte`` registra as condições do
resultado (snapshot, quantos registros casaram, execução completa ou parcial,
filtros relaxados, completude por campo e tipo de resultado), para quem monta
a resposta não precisar deduzir nada do texto.

Separado de src/structured_query.py em 2026-12-07 sem mudar a lógica; os
nomes continuam importáveis de lá.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Iterable, Optional, Sequence

from src import structured_db
from src.sql_query.detection import Consulta
from src.sql_query.execution import (
    _brl,
    _coluna_valor,
    _comparacao_esferas_insuficiente,
    _usa_modalidade,
    _where,
)
from src.structured_db import Banco


# Palavra do nome do banco que muda o órgão quando a pergunta não a diz:
# "Universidade do Estado do RJ" não é a "Universidade FEDERAL do Estado do RJ".
_QUALIFICADORES_DE_ORGAO = frozenset({"federal", "regional"})


def _descrever_termo(termo: str) -> str:
    return f"{termo} (TI: tecnologia da informação, informática, software, TIC)" if termo == "tecnologia" else termo


def _cabecalho(consulta: Consulta, total_tabela: int, termos: tuple[str, ...], juncao: str) -> str:
    if consulta.tabela == "pca_planos":
        origem = (
            f"Consulta SQL na tabela pca_planos: {total_tabela} plano(s) de contratações anual (PCA) de unidades do RJ presentes no corpus. "
            "É a soma só desses planos, NÃO o valor total do PCA do Estado."
        )
    else:
        origem = (
            f"Consulta SQL na tabela contratacoes: {total_tabela} registros da amostra PNCP/RJ. "
            "Contratos: valorGlobal; compras: homologado ou estimado. Valores informados, não pagamentos."
        )
        if consulta.pagamento_citado:
            origem += (" A pergunta fala em pagamento, mas o PNCP não registra pagamentos: o valor"
                       " abaixo é o contratado ou informado, não o que foi efetivamente pago.")
        if consulta.norma_citada:
            origem += (" A norma citada na pergunta NÃO é filtro desta conta: os contratos assinados do PNCP"
                       " não trazem o amparo legal, então o resultado vale para todos os registros com os"
                       " demais filtros, e não só para os que seguem essa norma.")
        if consulta.deduplicar:
            origem += (" Publicação de compra não é somada aos instrumentos vinculados no mesmo recorte."
                       + (" Na contagem por modalidade prevalece a compra." if _usa_modalidade(consulta)
                          else " Contratos/empenhos distintos são preservados; isto não é uma contagem de processos."))
    filtros = []
    if consulta.ano is not None:
        fim = consulta.ano_final or consulta.ano
        filtros.append(f"ano={consulta.ano}" if fim == consulta.ano else f"ano de {consulta.ano} a {fim}")
    if consulta.ano_desde is not None:
        filtros.append(f"ano>={consulta.ano_desde}")
    if consulta.ano_ate is not None:
        filtros.append(f"ano<={consulta.ano_ate}")

    if consulta.valor_min is not None:
        filtros.append(f"valor{'>' if consulta.valor_min_exclusivo else '>='}{_brl(consulta.valor_min)}")
    if consulta.valor_max is not None:
        filtros.append(f"valor{'<' if consulta.valor_max_exclusivo else '<='}{_brl(consulta.valor_max)}")
    if consulta.esfera:
        filtros.append(f"esfera={consulta.esfera}")
    if consulta.mes is not None and consulta.ano is not None:
        filtros.append(f"mês={consulta.mes:02d}/{consulta.ano}")
    if consulta.minimo_por_grupo is not None:
        filtros.append(f"só {consulta.agrupar_por} com {consulta.minimo_por_grupo} ou mais registros")
    if consulta.modalidades is not None:
        filtros.append(
            f"modalidade em {', '.join(consulta.modalidades)}" if consulta.modalidades
            else f"modalidade {' '.join(consulta.modalidade_termos)} (nenhum registro do corpus tem essa modalidade)"
        )
    if consulta.orgaos is not None:
        entidade = "unidade responsável" if consulta.papel_orgao == "unidade" else "órgão"
        filtros.append(
            f"{entidade} em {', '.join(consulta.orgaos[:5])}{'…' if len(consulta.orgaos) > 5 else ''}" if consulta.orgaos
            else f"{entidade} {' '.join(consulta.orgao_termos)} (nenhum {'órgão' if consulta.papel_orgao != 'unidade' else 'unidade responsável'} do corpus casa com esse nome)"
        )
    filtros.extend(
        f"{k}={v} (dígito verificador inválido: confira o número)"
        if k == "cnpj" and not structured_db.cnpj_valido(str(v)) else f"{k}={v}"
        for k, v in consulta.filtros_analiticos
    )
    if consulta.referencia_temporal:
        filtros.append(f"referência={consulta.referencia_temporal}")
    if consulta.campo:
        filtros.append(f"campo_valor={consulta.campo}")
    if consulta.tabela == "contratacoes" and (
        consulta.so_contratos or consulta.referencia_temporal == "assinatura" or consulta.campo == "valor_contratado"
    ):
        filtros.append("tipo_registro=contrato_assinado")
    if termos:
        filtros.append(f"objeto contém {(' e ' if juncao == 'AND' else ' ou ').join(map(_descrever_termo, termos))}")
    return f"{origem} Filtros: {', '.join(filtros) or 'nenhum'}. Cálculo: {consulta.tipo}."


def _palavras_casam(pedidas: Iterable[str], nome: str) -> bool:
    """Toda palavra pedida casa com alguma do nome, por prefixo nos dois sentidos:
    "secretaria saude" casa com "SECRETARIA DE ESTADO DE SAUDE" e com "SECRET ESTADO SAUDE"."""
    palavras = re.findall(r"[a-z]+", structured_db.normalizar(nome))
    return all(
        any(p.startswith(pedida) or (len(p) >= 4 and pedida.startswith(p)) for p in palavras)
        for pedida in pedidas
    )


def _orgao_casa(pedidas: tuple[str, ...], nome: str) -> bool:
    """O nome do banco é do órgão pedido: casa palavra a palavra ("prefeitura"
    vale também como "município") e não tem qualificador que a pergunta não diz."""
    palavras = set(re.findall(r"[a-z]+", structured_db.normalizar(nome)))
    if (palavras & _QUALIFICADORES_DE_ORGAO) - set(pedidas):
        return False
    variantes = [pedidas]
    if "prefeitura" in pedidas:
        variantes.append(tuple("municipio" if p == "prefeitura" else p for p in pedidas))
    return any(_palavras_casam(variante, nome) for variante in variantes)


def _resolver_valores(consulta: Consulta, banco: Banco) -> Consulta:
    """Troca os termos de modalidade e de órgão pelos valores do banco que casam.

    A comparação é feita aqui, sem acento e sem caixa, para valer igual no
    SQLite e no Postgres; o SQL recebe só ``coluna IN (...)``.
    """
    mudancas: dict[str, Any] = {}
    if consulta.tabela == "contratacoes" and not (
        consulta.so_contratos or consulta.referencia_temporal == "assinatura" or consulta.campo == "valor_contratado"
    ):
        try:  # base montada antes da coluna (ex.: Neon só de leitura desatualizado): sem deduplicar
            banco.consultar("SELECT numero_controle_compra FROM contratacoes LIMIT 1")
            mudancas["deduplicar"] = True
        except Exception:
            pass
    if consulta.modalidade_termos and consulta.tabela == "contratacoes":
        mudancas["modalidades"] = tuple(sorted(
            v for v in banco.distintos("contratacoes", "modalidade")
            if all(t in structured_db.normalizar(v) for t in consulta.modalidade_termos)
        ))
    # Órgão que o query_analysis não reconheceu (minúsculas, "Fundo", "Comando"…)
    # chega como termos do objeto; com duas palavras ou mais que formam o nome de
    # um órgão do banco ("comando aeronautica"), vira filtro de órgão.
    termos_como_orgao = (
        not consulta.orgao_termos and len(consulta.termos_objeto) >= 2 and consulta.tabela == "contratacoes"
        and not dict(consulta.filtros_analiticos).get("fornecedor")
    )
    if consulta.orgao_termos or termos_como_orgao:
        colunas = {
            "orgao": ("orgao_nome",),
            "unidade": ("unidade_nome",),
        }.get(consulta.papel_orgao, ("orgao_nome", "unidade_nome"))
        nomes_por_coluna = {coluna: banco.distintos(consulta.tabela, coluna) for coluna in colunas}
        nomes = set().union(*nomes_por_coluna.values())
        if consulta.orgao_termos:
            mudancas["orgaos"] = tuple(sorted(n for n in nomes if _orgao_casa(consulta.orgao_termos, n)))
        else:
            casados = tuple(sorted(n for n in nomes if _orgao_casa(consulta.termos_objeto, n)))
            if casados:
                mudancas.update(orgaos=casados, orgao_termos=consulta.termos_objeto, termos_objeto=())
    return replace(consulta, **mudancas) if mudancas else consulta


# Campos numéricos: ausente é NULL. Nos de texto, string vazia também é ausente.
_CAMPOS_NUMERICOS = frozenset({
    "valor", "valor_estimado", "valor_homologado", "valor_contratado", "valor_total", "quantidade_itens",
})


def _relaxamentos(tentativa: int, consulta: Consulta, termos: tuple[str, ...], juncao: str) -> list[str]:
    """O que foi afrouxado para chegar a este resultado; vazio = execução completa."""
    if tentativa <= 0:
        return []
    motivos = []
    if termos != consulta.termos_objeto:
        fora = [t for t in consulta.termos_objeto if t not in termos]
        if fora:
            motivos.append("termos de objeto ignorados: " + ", ".join(fora))
    if juncao != "AND" and len(termos) > 1:
        motivos.append("termos de objeto unidos com OU em vez de E")
    return motivos or ["termos de objeto relaxados"]


def _snapshot_do_banco(banco: Banco) -> tuple[Optional[str], Optional[str]]:
    """(versão do esquema, hash da origem) registrados na tabela ``meta``."""
    try:
        linhas = banco.consultar("SELECT chave, valor FROM meta")
    except Exception:
        return None, None
    valores = {str(l["chave"]): l["valor"] for l in linhas}
    return valores.get("schema_version"), valores.get("source_sha256")


def _vazio(campo: str) -> str:
    """Condição de campo ausente: NULL, e também string vazia nos de texto."""
    return f"{campo} IS NULL" if campo in _CAMPOS_NUMERICOS else f"({campo} IS NULL OR {campo} = '')"


def _completude(banco: Banco, tabela: str, where: str, parametros: list[Any],
                campos: Sequence[str]) -> list[dict[str, Any]]:
    """Conhecidos/desconhecidos por campo, sobre o recorte já filtrado.

    Uma consulta para todos os campos (era uma por campo, cada uma varrendo o
    mesmo recorte); ``campos`` vem das colunas reais do esquema.
    """
    if not campos:
        return []
    somas = ", ".join(f"SUM(CASE WHEN {_vazio(campo)} THEN 1 ELSE 0 END) AS d{indice}"
                      for indice, campo in enumerate(campos))
    linha = banco.consultar(f"SELECT COUNT(*) AS n, {somas} FROM {tabela}{where}", parametros)[0]
    total_campo = int(linha["n"] or 0)
    saida: list[dict[str, Any]] = []
    for indice, campo in enumerate(campos):
        desconhecidos = int(linha[f"d{indice}"] or 0)
        saida.append({"campo": campo, "conhecidos": total_campo - desconhecidos, "desconhecidos": desconhecidos})
    return saida


def _preencher_recorte(recorte: dict[str, Any], consulta: Consulta, banco: Banco, total: int,
                       correspondentes: int, termos: tuple[str, ...], juncao: str,
                       relaxados: list[str]) -> None:
    """Preenche o recorte em ``recorte``, validando campo contra as colunas reais."""
    from src.schema import CampoCompletude, RecorteConsulta, TipoResultado

    where, parametros = _where(consulta, termos, juncao)
    colunas = set(structured_db._TABELAS[consulta.tabela])
    campos = [c for c in dict(consulta.filtros_analiticos) if c in colunas]
    # O campo de valor é o que a conta realmente usa (_coluna_valor), não só o
    # pedido explicitamente: senão a completude fica vazia em conta padrão.
    valor_col = _coluna_valor(consulta)
    if valor_col in colunas and valor_col not in campos:
        campos.append(valor_col)
    completude = _completude(banco, consulta.tabela, where, parametros, campos)

    # Tipo de resultado: zero registros, soma zero e cálculo indisponível são
    # coisas diferentes e não podem virar o mesmo texto.
    tipo = TipoResultado.REGISTROS
    motivo: Optional[str] = None
    disponivel = True
    if not correspondentes:
        tipo = TipoResultado.SEM_CORRESPONDENCIA
    elif consulta.tipo in {"estatistica", "agrupamento", "evolucao"} and consulta.metrica in {
        "soma", "media", "mediana", "minimo", "maximo",
    }:
        valor_col = _coluna_valor(consulta) if consulta.tabela == "contratacoes" else "valor_total"
        if valor_col not in colunas:
            disponivel, tipo = False, TipoResultado.CALCULO_INDISPONIVEL
            motivo = f"coluna de valor {valor_col} fora do esquema"
        else:
            linha = banco.consultar(
                f"SELECT COUNT({valor_col}) AS conhecidos FROM {consulta.tabela}{where}", parametros)[0]
            if not int(linha["conhecidos"] or 0):
                disponivel, tipo = False, TipoResultado.CALCULO_INDISPONIVEL
                motivo = "nenhum registro do recorte tem o campo de valor preenchido"
            elif consulta.metrica == "soma":
                soma = banco.consultar(f"SELECT SUM({valor_col}) AS s FROM {consulta.tabela}{where}", parametros)[0]["s"]
                if float(soma or 0) == 0.0:
                    tipo = TipoResultado.SOMA_ZERO

    # Comparação entre esferas sem duas esferas com valor: a conta existe, mas
    # não sustenta a comparação pedida.
    if (consulta.comparacao_esferas and correspondentes
            and tipo in {TipoResultado.REGISTROS, TipoResultado.SOMA_ZERO}):
        por_esfera: dict[str, list[float]] = {}
        for linha in banco.consultar(
                f"SELECT esfera, {_coluna_valor(consulta)} AS valor FROM {consulta.tabela}{where}", parametros):
            if linha["valor"] is not None:
                por_esfera.setdefault(linha["esfera"] or "não informada", []).append(float(linha["valor"]))
        insuficiente = _comparacao_esferas_insuficiente(consulta, por_esfera)
        if insuficiente:
            tipo, motivo = TipoResultado.COMPARACAO_INSUFICIENTE, insuficiente

    versao, hash_origem = _snapshot_do_banco(banco)
    modelo = RecorteConsulta(
        tabela=consulta.tabela,
        snapshot_versao=versao,
        snapshot_hash=hash_origem,
        registros_no_snapshot=int(total),
        registros_correspondentes=int(correspondentes),
        execucao="parcial" if relaxados else "completa",
        filtros_relaxados=list(relaxados),
        calculo=consulta.tipo,
        calculo_disponivel=disponivel,
        calculo_motivo=motivo,
        tipo_resultado=tipo,
        completude=[CampoCompletude(**c) for c in completude],
    )
    recorte.update(modelo.model_dump(mode="json"))
