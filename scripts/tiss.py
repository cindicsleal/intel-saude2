"""R11 — Microdados TISS da ANS: cubos históricos e recortes sob demanda.

Fonte: https://dadosabertos.ans.gov.br/FTP/PDA/TISS/  (verificado em 12/12/2026)
  AMBULATORIAL/<ano>/<UF>/<UF>_<AAAAMM>_AMB_{CONS,DET,REM}.zip, anos 2015 a 2025
  Tamanho: SP 2025 = ~500 MB (CONS) + ~350 MB (DET) compactados POR MÊS; RS ~45 + ~40 MB.
  Nota técnica: DICIONARIO/nota_tecnica_pda_2026_conjuntos_de_dados_do_TISS.pdf
    - CONS: 1 linha por evento de atenção; DET: 1 linha por procedimento/item do evento;
      ligação por ID_EVENTO_ATENCAO_SAUDE. Procedimento = CD_TABELA_REFERENCIA + CD_PROCEDIMENTO.
    - Publicação ANUAL; a ANS reprocessa arquivos ao longo do ano (datas diferentes por UF).
    - Dicionário muda em 2023 (até 2022 x a partir de 2023): usar 2023+ como série padrão.
    - Até 2022 o DET não tem QT_ITEM_EVENTO_PAGO nem VL_ITEM_EVENTO_PAGO, e o CONS não tem
      valor nenhum (VL_EVENTO_*). Esses anos rodam como "só informado": qt_paga, vl_pago e
      vl_total_* saem NULL (não zero) e as contas do resumo usam vl_informado.
      VL_ITEM_PAGO_FORNECEDOR (pago a fornecedor) não é o valor pago pela operadora:
      nunca entra no lugar de vl_pago.
    - Valores zerados podem ser contratos pré-estabelecidos (não é ausência de atendimento).
    - Glosa só no nível do evento. REM não é pagamento. PORTE = porte atual da operadora.

Por que cubo: o bruto de um ano tem dezenas de GB. A rotina lê UF por UF, mês a mês,
agrega com DuckDB e apaga o bruto. Os agentes só consultam os cubos (parquet, poucos MB).

Categorias assistenciais (scripts/depara_sip.py): cada item recebe a categoria do Mapa Assistencial
da ANS (A.01 consultas, A.02 pronto-socorro, B outros ambulatoriais, C exames, D terapias,
E internações, H demais despesas, I odontologia) pela Tabela DE-PARA SIP-TUSS oficial.
  - procedimento da TUSS 22 com correspondência: categoria do de-para (fora de internação, a
    categoria ambulatorial); consulta A.01 de CBO não médico (fisioterapia, nutrição, fonoaudiologia,
    terapia ocupacional, psicologia) vai para B;
  - item sem correspondência (diária, taxa, material, medicamento, código próprio): herda a categoria
    do procedimento de maior valor pago do mesmo evento (anos só informado: maior valor informado);
    sem nenhum, H (tabelas 18, 19, 20) ou X;
  - arquivo hospitalar (HOSP): tudo E;
  - X = sem classificação; NA = de-para indisponível. A participação de X é medida no resumo.

Cubos (1 parquet por UF-mês; o modo --consolidar junta por ano):
  cat  : ano_mes, uf, categoria, item_sip, natureza, modalidade, porte,
         eventos, qt_paga, vl_pago, qt_informada, vl_informado, qt_paga_com_valor, vl_pago_com_valor
         -> a visão por categoria; item_sip é o nível 2 (ex.: C.07 endoscopia)
  proc : ano_mes, uf, categoria, tabela, procedimento, modalidade, porte,
         eventos, qt_paga, vl_pago, qt_informada, vl_informado, qt_paga_com_valor, vl_pago_com_valor
         -> preço médio pago = vl_pago_com_valor / qt_paga_com_valor (exclui valores zerados)
  mun  : ano_mes, uf, municipio_prestador, categoria, grupo_tuss, modalidade,
         qt_paga, vl_pago, qt_informada, vl_informado
  cbo  : ano_mes, uf, cbo, tipo_consulta, modalidade, porte,
         eventos, vl_total_pago, vl_total_glosa, qt_informada, vl_total_informado
         (nível evento: valores do CONS; qt_informada = soma das quantidades informadas de
          todos os itens do evento no DET, inclusive materiais e medicamentos)
  esp  : ano_mes, uf, especialidade, natureza, modalidade,
         eventos, qt_paga, vl_pago, qt_informada, vl_informado
         -> especialidade do PROCEDIMENTO PRINCIPAL do evento (o da TUSS 22 de maior valor pago; anos só
            informado: maior valor informado), pelas regras de config/especialidades_tuss.csv; todos os
            itens do evento (medicamentos, materiais, taxas) vão junto. Ex.: quimioterapia com os
            antineoplásicos. "outras" = evento sem procedimento das regras.

Uso:
  python scripts/tiss.py cubo --ano 2025 --uf RS            # um estado, 12 meses
  python scripts/tiss.py cubo --ano 2025 --uf RS --meses 1  # teste rápido
  python scripts/tiss.py consolidar --ano 2025              # junta as partes em 3 parquets
  python scripts/tiss.py recortes                           # executa pedidos pendentes
  python scripts/tiss.py cubo --cons X.zip --det Y.zip --uf RS --ano 2025 --meses 1 (teste local)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import shutil
import zipfile
from pathlib import Path

import duckdb

import depara_sip
from common import (DADOS, PDA, RAIZ, LayoutMudou, agora, baixar, log, normalizar,
                    pasta_temp, registrar, sair_com_erro)

TIPOS = {"AMB": "AMBULATORIAL", "HOSP": "HOSPITALAR"}  # HOSP: nomes de arquivo não verificados
UFS = ("AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO").split()
SAIDA = RAIZ / "saida" / "tiss"
PEDIDOS = RAIZ / "config" / "recortes_tiss.csv"
RECORTES = DADOS / "tiss" / "recortes"

# campo lógico -> nomes possíveis (procurados primeiro no DET, depois no CONS)
CAMPOS = {
    "id": ["ID_EVENTO_ATENCAO_SAUDE"],
    "tabela": ["CD_TABELA_REFERENCIA"],
    "procedimento": ["CD_PROCEDIMENTO"],
    "qt_paga": ["QT_ITEM_EVENTO_PAGO"],           # só existe a partir de 2023
    "qt_informada": ["QT_ITEM_EVENTO_INFORMADO"],
    "vl_pago": ["VL_ITEM_EVENTO_PAGO"],           # só a partir de 2023; NÃO usar VL_ITEM_PAGO_FORNECEDOR
    "vl_informado": ["VL_ITEM_EVENTO_INFORMADO"],
    "modalidade": ["NM_MODALIDADE", "CD_MODALIDADE"],
    "porte": ["PORTE"],
    "municipio_prestador": ["CD_MUNICIPIO_PRESTADOR"],
    "municipio_beneficiario": ["CD_MUNICIPIO_BENEFICIARIO"],
    "cbo": ["CBO"],
    "tipo_consulta": ["TIPO_CONSULTA"],
    "tipo_atendimento": ["CD_TIPO_ATENDIMENTO", "TIPO_ATENDIMENTO"],
    "carater": ["CD_CARATER_ATENDIMENTO", "CARATER_ATENDIMENTO"],
    "regime": ["CD_REGIME_ATENDIMENTO", "REGIME_ATENDIMENTO"],
    "faixa_etaria": ["FAIXA_ETARIA"],
    "sexo": ["SEXO"],
    "vl_total_pago": ["VL_EVENTO_PAGO", "VL_TOTAL_PAGO_EVENTO"],
    "vl_total_glosa": ["VL_EVENTO_GLOSA", "VL_TOTAL_GLOSA_EVENTO"],
    "vl_total_informado": ["VL_EVENTO_INFORMADO", "VL_TOTAL_INFORMADO"],
}
OBRIGATORIOS_DET = ["id", "procedimento"]
PAGOS_DET = ["qt_paga", "vl_pago"]  # os dois (2023+) ou nenhum (até 2022: ano "só informado")
NULO = "CAST(NULL AS DOUBLE)"
DIMENSOES_RECORTE = ["ano_mes", "uf", "municipio_prestador", "municipio_beneficiario", "tabela",
                     "procedimento", "grupo_tuss", "categoria", "item_sip", "natureza", "modalidade",
                     "porte", "cbo", "faixa_etaria", "sexo", "tipo_atendimento", "tipo_consulta", "carater",
                     "regime"]
# CBO 2002 de profissionais não médicos cujas consultas o SIP conta em B (conferir na lista do CBO)
CBO_NAO_MEDICO = ("2236", "2237", "2238", "2239", "2515")
NATUREZA = """CASE tabela WHEN '22' THEN 'procedimento' WHEN '18' THEN 'diárias, taxas e gases'
              WHEN '19' THEN 'materiais e OPME' WHEN '20' THEN 'medicamentos'
              ELSE 'outras tabelas (próprias, pacotes)' END"""


# ------------------------------------------------------------------ leitura de um UF-mês

def num(expr: str) -> str:
    """Texto -> número, aceitando '1.234,56', '1234,56' e '1234.56'."""
    return (f"TRY_CAST(CASE WHEN {expr} LIKE '%,%' THEN REPLACE(REPLACE({expr}, '.', ''), ',', '.') "
            f"ELSE {expr} END AS DOUBLE)")


def extrair(zip_path: Path, destino: Path) -> Path:
    with zipfile.ZipFile(zip_path) as z:
        nomes = [n for n in z.namelist() if n.lower().endswith(".csv")]
        if not nomes:
            raise LayoutMudou(f"{zip_path.name}: sem CSV dentro")
        z.extract(nomes[0], destino)
    zip_path.unlink()  # economiza disco: o runner do GitHub tem ~14 GB
    return destino / nomes[0]


class Mes:
    """Um UF-mês carregado como views DuckDB 'det' e 'cons' com colunas lógicas."""

    def __init__(self, con, uf: str, ano_mes: str, det_csv: Path, cons_csv: Path, tipo: str = "AMB"):
        self.con, self.uf, self.ano_mes, self.tipo = con, uf, ano_mes, tipo
        self.com_depara = carregar_depara(con)
        cols_det = self._colunas(det_csv)
        cols_cons = self._colunas(cons_csv)
        self.origem = {}  # campo -> ("det"|"cons", coluna real)
        for campo, nomes in CAMPOS.items():
            for fonte, cols in (("det", cols_det), ("cons", cols_cons)):
                achou = next((cols[normalizar(n)] for n in nomes if normalizar(n) in cols), None)
                if achou:
                    self.origem[campo] = (fonte, achou)
                    break
        def no_det(c):
            return c in self.origem and self.origem[c][0] == "det"
        faltando = [c for c in OBRIGATORIOS_DET if not no_det(c)]
        pagos = [c for c in PAGOS_DET if no_det(c)]
        self.tem_pago = len(pagos) == len(PAGOS_DET)
        if pagos and not self.tem_pago:  # só metade do par pago: layout desconhecido
            faltando += [c for c in PAGOS_DET if c not in pagos]
        if not self.tem_pago and not no_det("vl_informado"):
            faltando.append("vl_pago ou vl_informado")
        if faltando or normalizar("ID_EVENTO_ATENCAO_SAUDE") not in cols_cons:
            raise LayoutMudou(f"{uf} {ano_mes}: campos obrigatórios ausentes {faltando}; "
                              f"DET={list(cols_det.values())[:40]} CONS={list(cols_cons.values())[:40]}")
        if not self.tem_pago:
            log(f"{uf} {ano_mes}: DET sem quantidade/valor pago (layout até 2022): só informado; "
                "qt_paga e vl_pago ficam NULL")
        ausentes = [c for c in CAMPOS if c not in self.origem]
        if ausentes:
            log(f"{uf} {ano_mes}: campos não encontrados (ficam 'NA'): {ausentes}")
        opts = "header=true, all_varchar=true, auto_detect=true, sample_size=20000, ignore_errors=true"
        con.execute(f"CREATE OR REPLACE VIEW det_raw AS SELECT * FROM read_csv('{det_csv}', {opts})")
        con.execute(f"CREATE OR REPLACE VIEW cons_raw AS SELECT * FROM read_csv('{cons_csv}', {opts})")

    def _colunas(self, csv_path: Path) -> dict:
        rel = self.con.execute(
            f"DESCRIBE SELECT * FROM read_csv('{csv_path}', header=true, all_varchar=true, "
            f"auto_detect=true, sample_size=1000)").fetchall()
        return {normalizar(r[0]): r[0] for r in rel}

    def col(self, campo: str, numerico=False) -> str:
        if campo not in self.origem:
            return "0.0" if numerico else "'NA'"
        fonte, real = self.origem[campo]
        ref = f'{"d" if fonte == "det" else "c"}."{real}"'
        return num(ref) if numerico else f"COALESCE(NULLIF(TRIM({ref}), ''), 'NA')"

    def medida(self, campo: str) -> str:
        """Medida numérica; NULL (não zero) quando a coluna não existe no arquivo do ano."""
        return f"COALESCE({self.col(campo, True)}, 0)" if campo in self.origem else NULO

    def base_det(self) -> str:
        """1 linha por item do DET, ligado ao evento (CONS) e com a categoria assistencial."""
        cbo_nm = " OR ".join(f"cbo LIKE '{c}%'" for c in CBO_NAO_MEDICO)
        ordem = "vl_pago" if self.tem_pago else "vl_informado"  # só informado: vl_pago é NULL
        janela = (f"OVER (PARTITION BY id ORDER BY {ordem} DESC "
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)")
        if self.tipo == "HOSP":
            categoria, item = "'E'", "COALESCE(item_hosp, 'NA')"
        elif not self.com_depara:
            categoria, item = "'NA'", "'NA'"
        else:
            cat_item = f"CASE WHEN categoria_amb = 'A.01' AND ({cbo_nm}) THEN 'B' ELSE categoria_amb END"
            categoria = (f"COALESCE({cat_item}, FIRST_VALUE({cat_item} IGNORE NULLS) {janela}, "
                         "CASE WHEN tabela IN ('18', '19', '20') THEN 'H' ELSE 'X' END)")
            item = "COALESCE(item_amb, 'NA')"
        return f"""
          SELECT * EXCLUDE (categoria_amb, item_amb, categoria_hosp, item_hosp),
                 {categoria} AS categoria, {item} AS item_sip, {NATUREZA} AS natureza
          FROM ({self._itens()}) i"""

    def _itens(self) -> str:
        """SELECT com 1 linha por item do DET, já ligado ao evento (CONS) e ao de-para TUSS x SIP."""
        idc = self.origem["id"][1]
        id_cons = next(c for c in self.con.execute("DESCRIBE cons_raw").fetchall()
                       if normalizar(c[0]) == "ID_EVENTO_ATENCAO_SAUDE")[0]
        proc = self.col("procedimento")
        tab = self.col("tabela")
        return f"""
          SELECT '{self.ano_mes}' AS ano_mes, '{self.uf}' AS uf,
                 d."{idc}" AS id, {tab} AS tabela, {proc} AS procedimento,
                 CASE WHEN {tab} = '22' THEN LEFT({proc}, 3) ELSE 'tab_' || {tab} END AS grupo_tuss,
                 {self.col('modalidade')} AS modalidade, {self.col('porte')} AS porte,
                 {self.col('municipio_prestador')} AS municipio_prestador,
                 {self.col('municipio_beneficiario')} AS municipio_beneficiario,
                 {self.col('cbo')} AS cbo, {self.col('faixa_etaria')} AS faixa_etaria,
                 {self.col('sexo')} AS sexo, {self.col('tipo_atendimento')} AS tipo_atendimento,
                 {self.col('tipo_consulta')} AS tipo_consulta, {self.col('carater')} AS carater,
                 {self.col('regime')} AS regime,
                 dp.categoria_amb, dp.item_amb, dp.categoria_hosp, dp.item_hosp,
                 {self.medida('qt_paga')} AS qt_paga,
                 {self.medida('vl_pago')} AS vl_pago,
                 {self.medida('qt_informada')} AS qt_informada,
                 COALESCE({self.col('vl_informado', True)}, 0) AS vl_informado
          FROM det_raw d LEFT JOIN cons_raw c ON d."{idc}" = c."{id_cons}"
          LEFT JOIN depara dp ON {tab} = '22' AND regexp_replace({proc}, '[^0-9]', '', 'g') = dp.tuss """

    def base_cons(self) -> str:
        id_cons = next(c for c in self.con.execute("DESCRIBE cons_raw").fetchall()
                       if normalizar(c[0]) == "ID_EVENTO_ATENCAO_SAUDE")[0]
        # usa só colunas que existem no CONS (campo vindo do DET não serve aqui)
        def do_cons(campo):
            return self.origem.get(campo, ("", ""))[0] == "cons"

        def cc(campo):
            return self.col(campo) if do_cons(campo) else "'NA'"

        def vl(campo):  # valor do evento; NULL quando o CONS do ano não tem a coluna (até 2022)
            return self.medida(campo) if do_cons(campo) else NULO

        # quantidade informada do evento = soma dos itens no DET (o CONS não tem quantidade)
        qt, junta = NULO, ""
        if self.origem.get("qt_informada", ("", ""))[0] == "det":
            idc = self.origem["id"][1]
            qt = "q.qt_informada"
            junta = (f'LEFT JOIN (SELECT d."{idc}" AS id_det, SUM({self.medida("qt_informada")}) '
                     f'AS qt_informada FROM det_raw d GROUP BY 1) q ON q.id_det = c."{id_cons}"')
        return f"""
          SELECT '{self.ano_mes}' AS ano_mes, '{self.uf}' AS uf, c."{id_cons}" AS id,
                 {cc('cbo')} AS cbo, {cc('tipo_consulta')} AS tipo_consulta,
                 {cc('modalidade')} AS modalidade, {cc('porte')} AS porte,
                 {vl('vl_total_pago')} AS vl_total_pago,
                 {vl('vl_total_glosa')} AS vl_total_glosa,
                 {vl('vl_total_informado')} AS vl_total_informado,
                 {qt} AS qt_informada
          FROM cons_raw c {junta}"""


def carregar_depara(con) -> bool:
    """Carrega o de-para TUSS x SIP uma vez por conexão; False se indisponível."""
    if con.execute("SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = 'depara'").fetchone()[0]:
        return con.execute("SELECT COUNT(*) > 0 FROM depara").fetchone()[0]
    arq = depara_sip.garantir()
    if arq:
        con.execute(f"CREATE TABLE depara AS SELECT tuss, categoria_amb, item_amb, categoria_hosp, item_hosp "
                    f"FROM read_csv('{arq}', header=true, all_varchar=true)")
        return True
    con.execute("CREATE TABLE depara (tuss VARCHAR, categoria_amb VARCHAR, item_amb VARCHAR, "
                "categoria_hosp VARCHAR, item_hosp VARCHAR)")
    return False


def _regras_especialidade() -> str:
    """CASE SQL a partir de config/especialidades_tuss.csv (código completo ou prefixo da TUSS 22)."""
    arq = RAIZ / "config" / "especialidades_tuss.csv"
    if not arq.exists():
        return "'outras'"
    casos = []
    with open(arq, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cods = [c.strip() for c in r["codigos_tuss"].split(";") if c.strip().isdigit()]
            if cods:
                cond = " OR ".join(f"p.proc_principal LIKE '{c}%'" for c in cods)
                nome = r["especialidade"].replace("'", "")
                casos.append(f"WHEN {cond} THEN '{nome}'")
    return "CASE " + " ".join(casos) + " ELSE 'outras' END" if casos else "'outras'"


def _cubo_esp(m: "Mes") -> str:
    """Procedimento principal = TUSS 22 de maior valor pago do evento; nos anos só informado
    (vl_pago NULL) ordena por vl_informado, senão arg_max devolveria NULL e tudo cairia em 'outras'."""
    ordem = "vl_pago" if m.tem_pago else "vl_informado"
    return f"""
        WITH b AS ({m.base_det()}),
        p AS (SELECT id, arg_max(procedimento, {ordem}) AS proc_principal FROM b WHERE tabela = '22' GROUP BY id)
        SELECT b.ano_mes, b.uf, {_regras_especialidade()} AS especialidade, b.natureza, b.modalidade,
               COUNT(DISTINCT b.id) AS eventos, SUM(b.qt_paga) AS qt_paga, SUM(b.vl_pago) AS vl_pago,
               SUM(b.qt_informada) AS qt_informada, SUM(b.vl_informado) AS vl_informado
        FROM b LEFT JOIN p USING (id) GROUP BY ALL"""


CUBOS = {
    "cat": lambda m: f"""
        SELECT ano_mes, uf, categoria, item_sip, natureza, modalidade, porte,
               COUNT(DISTINCT id) AS eventos, SUM(qt_paga) AS qt_paga, SUM(vl_pago) AS vl_pago,
               SUM(qt_informada) AS qt_informada, SUM(vl_informado) AS vl_informado,
               SUM(CASE WHEN vl_pago > 0 THEN qt_paga END) AS qt_paga_com_valor,
               SUM(CASE WHEN vl_pago > 0 THEN vl_pago END) AS vl_pago_com_valor
        FROM ({m.base_det()}) GROUP BY ALL""",
    "proc": lambda m: f"""
        SELECT ano_mes, uf, categoria, tabela, procedimento, modalidade, porte,
               COUNT(DISTINCT id) AS eventos, SUM(qt_paga) AS qt_paga, SUM(vl_pago) AS vl_pago,
               SUM(qt_informada) AS qt_informada, SUM(vl_informado) AS vl_informado,
               SUM(CASE WHEN vl_pago > 0 THEN qt_paga END) AS qt_paga_com_valor,
               SUM(CASE WHEN vl_pago > 0 THEN vl_pago END) AS vl_pago_com_valor
        FROM ({m.base_det()}) GROUP BY ALL""",
    "mun": lambda m: f"""
        SELECT ano_mes, uf, municipio_prestador, categoria, grupo_tuss, modalidade,
               SUM(qt_paga) AS qt_paga, SUM(vl_pago) AS vl_pago,
               SUM(qt_informada) AS qt_informada, SUM(vl_informado) AS vl_informado
        FROM ({m.base_det()}) GROUP BY ALL""",
    "esp": _cubo_esp,
    "cbo": lambda m: f"""
        SELECT ano_mes, uf, cbo, tipo_consulta, modalidade, porte,
               COUNT(*) AS eventos, SUM(vl_total_pago) AS vl_total_pago,
               SUM(vl_total_glosa) AS vl_total_glosa, SUM(qt_informada) AS qt_informada,
               SUM(vl_total_informado) AS vl_total_informado
        FROM ({m.base_cons()}) GROUP BY ALL""",
}


def conexao(tmp: Path):
    con = duckdb.connect()
    con.execute(f"SET temp_directory='{tmp / 'duck'}'")
    con.execute("SET memory_limit='5GB'")
    con.execute("SET preserve_insertion_order=false")
    return con


def carregar_mes(con, tmp: Path, tipo: str, ano: int, uf: str, mes: int,
                 cons_local: str | None = None, det_local: str | None = None) -> Mes:
    ano_mes = f"{ano}{mes:02d}"
    pasta = tmp / f"{uf}_{ano_mes}"
    pasta.mkdir(parents=True, exist_ok=True)
    arquivos = {}
    for parte, local in (("CONS", cons_local), ("DET", det_local)):
        if local:
            z = pasta / Path(local).name
            shutil.copy(local, z)
            meta = {"url": "local:" + Path(local).name}
        else:
            nome = f"{uf}_{ano_mes}_{tipo}_{parte}.zip"
            url = f"{PDA}TISS/{TIPOS[tipo]}/{ano}/{uf}/{nome}"
            z = pasta / nome
            meta = baixar(url, z)
        registrar("R11_tiss", meta, 0, f"{uf}_{ano_mes}_{parte}")
        arquivos[parte] = extrair(z, pasta)
    return Mes(con, uf, ano_mes, arquivos["DET"], arquivos["CONS"], tipo)


# ------------------------------------------------------------------ modos

def modo_cubo(a) -> None:
    tmp = pasta_temp()
    con = conexao(tmp)
    meses = range(1, (a.meses or 12) + 1)
    for uf in a.uf.split(","):
        for mes in meses:
            ano_mes = f"{a.ano}{mes:02d}"
            m = carregar_mes(con, tmp, a.tipo, a.ano, uf, mes, a.cons, a.det)
            for nome, sql in CUBOS.items():
                destino = SAIDA / a.tipo.lower() / nome / f"ano={a.ano}" / f"{uf}_{ano_mes}.parquet"
                destino.parent.mkdir(parents=True, exist_ok=True)
                con.execute(f"COPY ({sql(m)}) TO '{destino}' (FORMAT parquet, COMPRESSION zstd)")
            tot = con.execute(f"SELECT SUM(vl_pago), SUM(vl_informado), COUNT(*) "
                              f"FROM ({m.base_det()})").fetchone()
            if m.tem_pago:
                log(f"{uf} {ano_mes}: {tot[2]:,} itens; valor pago R$ {tot[0] or 0:,.0f}")
            else:
                log(f"{uf} {ano_mes}: {tot[2]:,} itens; só informado: valor informado R$ {tot[1] or 0:,.0f}")
                registrar("R11_tiss", {"url": ""}, tot[2],
                          f"{uf}_{ano_mes}: só informado (DET sem QT/VL pago; qt_paga e vl_pago NULL)")
            if not tot[2]:
                raise LayoutMudou(f"{uf} {ano_mes}: DET vazio")
            shutil.rmtree(tmp / f"{uf}_{ano_mes}", ignore_errors=True)


def modo_consolidar(a) -> None:
    con = duckdb.connect()
    base = SAIDA / a.tipo.lower()
    resumo_dir = DADOS / "tiss"
    resumo_dir.mkdir(parents=True, exist_ok=True)
    for nome in CUBOS:
        partes = base / nome / f"ano={a.ano}"
        if not any(partes.glob("*.parquet")):
            raise LayoutMudou(f"nenhuma parte em {partes}")
        destino = base / f"tiss_{a.tipo.lower()}_{nome}_{a.ano}.parquet"
        con.execute(f"COPY (SELECT * FROM read_parquet('{partes}/*.parquet')) TO '{destino}' "
                    "(FORMAT parquet, COMPRESSION zstd)")
        log(f"{destino.name}: {destino.stat().st_size / 1e6:.1f} MB")
    # ano "só informado" (até 2022): nenhuma linha com vl_pago; as contas usam vl_informado
    com_pago, linhas = con.execute(f"SELECT COUNT(vl_pago), COUNT(*) FROM "
                                   f"read_parquet('{base}/proc/ano={a.ano}/*.parquet')").fetchone()
    if 0 < com_pago < linhas:
        raise LayoutMudou(f"{a.ano}: partes com e sem valor pago no mesmo ano; reprocessar as UFs do ano")
    so_informado = com_pago == 0
    val = "vl_informado" if so_informado else "vl_pago"
    if so_informado:
        log(f"{a.ano}: ano só informado (arquivos sem QT/VL pago); resumo e participação usam vl_informado")
        registrar("R11_tiss", {"url": ""}, linhas,
                  f"tiss_{a.tipo.lower()}_{a.ano}: só informado (qt_paga, vl_pago e vl_total_* NULL; "
                  "resumo e participação sobre vl_informado)")
    # resumo pequeno, versionado no git: UF x mês x modalidade (para conferência e uso rápido)
    resumo = resumo_dir / f"resumo_{a.tipo.lower()}_{a.ano}.csv"
    extra = (", SUM(qt_informada) AS qt_informada, SUM(vl_informado) AS vl_informado, "
             "'informado' AS base_valor") if so_informado else ""
    con.execute(f"""COPY (SELECT ano_mes, uf, modalidade, SUM(eventos) AS eventos_proc,
                    SUM(qt_paga) AS qt_paga, SUM(vl_pago) AS vl_pago{extra}
                    FROM read_parquet('{base}/proc/ano={a.ano}/*.parquet') GROUP BY ALL ORDER BY ALL)
                    TO '{resumo}' (HEADER, DELIMITER ',')""")
    log(f"resumo gravado: {resumo.relative_to(RAIZ)}")
    # categorias por UF e ano, com a participação de cada uma e a fatia sem classificação (X/NA)
    cat = resumo_dir / f"categorias_{a.tipo.lower()}_{a.ano}.csv"
    extra_in = ", SUM(vl_informado) AS vl_informado" if so_informado else ""
    extra_out = ", 'informado' AS base_valor" if so_informado else ""
    con.execute(f"""COPY (SELECT *, ROUND(100 * {val} / NULLIF(SUM({val}) OVER (PARTITION BY uf), 0), 2)
                    AS participacao_pct{extra_out} FROM (SELECT uf, categoria, SUM(eventos) AS eventos,
                    SUM(vl_pago) AS vl_pago{extra_in}
                    FROM read_parquet('{base}/cat/ano={a.ano}/*.parquet') GROUP BY ALL) ORDER BY uf, categoria)
                    TO '{cat}' (HEADER, DELIMITER ',')""")
    sem = con.execute(f"""SELECT 100 * SUM(CASE WHEN categoria IN ('X', 'NA') THEN {val} END)
                          / NULLIF(SUM({val}), 0)
                          FROM read_parquet('{base}/cat/ano={a.ano}/*.parquet')""").fetchone()[0] or 0
    rotulo = "valor informado" if so_informado else "valor pago"
    log(f"categorias gravadas: {cat.relative_to(RAIZ)}; {rotulo} sem classificação: {sem:.1f}%"
        + (" (ACIMA DE 5%: revisar o de-para antes de publicar)" if sem > 5 else ""))


def ler_pedidos() -> list[dict]:
    if not PEDIDOS.exists():
        return []
    with open(PEDIDOS, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def gravar_pedidos(linhas: list[dict]) -> None:
    with open(PEDIDOS, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0].keys()))
        w.writeheader()
        w.writerows(linhas)


def sql_recorte(m: Mes, p: dict) -> str:
    dims = [d.strip() for d in p["dimensoes"].split(",") if d.strip()]
    invalidas = [d for d in dims if d not in DIMENSOES_RECORTE]
    if invalidas:
        raise ValueError(f"dimensões não permitidas: {invalidas}")
    filtros = []
    for campo, coluna in (("filtro_procedimento", "procedimento"), ("filtro_grupo_tuss", "grupo_tuss"),
                          ("filtro_categoria", "categoria"), ("filtro_item_sip", "item_sip"),
                          ("filtro_cbo", "cbo"), ("filtro_municipio", "municipio_prestador"),
                          ("filtro_modalidade", "modalidade")):
        valores = [v.strip().replace("'", "") for v in (p.get(campo) or "").split(";") if v.strip()]
        if valores:
            filtros.append("(" + " OR ".join(f"{coluna} LIKE '{v}%'" for v in valores) + ")")
    where = ("WHERE " + " AND ".join(filtros)) if filtros else ""
    sel = ", ".join(dims) + ", " if dims else ""
    return f"""SELECT {sel} COUNT(DISTINCT id) AS eventos, SUM(qt_paga) AS qt_paga,
                SUM(vl_pago) AS vl_pago, SUM(CASE WHEN vl_pago > 0 THEN qt_paga END) AS qt_paga_com_valor,
                SUM(CASE WHEN vl_pago > 0 THEN vl_pago END) AS vl_pago_com_valor,
                SUM(qt_informada) AS qt_informada, SUM(vl_informado) AS vl_informado
             FROM ({m.base_det()}) {where} {'GROUP BY ALL' if dims else ''}"""


def modo_recortes(a) -> None:
    pedidos = ler_pedidos()
    pendentes = [p for p in pedidos if p["status"].strip().lower() == "pendente"]
    if not pendentes:
        log("nenhum recorte pendente")
        return
    RECORTES.mkdir(parents=True, exist_ok=True)
    for p in pendentes[: a.max]:
        ufs = [u.strip() for u in p["ufs"].split(",") if u.strip()]
        n_meses = len(p["meses"].split(",")) if p.get("meses") else 12
        if a.limite and (len(ufs) * n_meses > a.limite or "SP" in ufs):
            p["status"], p["concluido_em"] = "grande", agora()
            p["arquivo"] = (f"{len(ufs) * n_meses} UF-meses (limite {a.limite}) ou inclui SP: "
                            "rodar no repositório público com pedido só em códigos, ou reduzir o recorte")
            log(f"recorte {p['id']} marcado como grande")
            continue
        log(f"recorte {p['id']}: {p['descricao']}")
        tmp = pasta_temp()
        con = conexao(tmp)
        partes = []
        try:
            meses = [int(x) for x in p["meses"].split(",")] if p.get("meses") else range(1, 13)
            for uf in p["ufs"].split(","):
                for mes in meses:
                    m = carregar_mes(con, tmp, p.get("tipo") or "AMB", int(p["ano"]), uf.strip(), mes)
                    parte = tmp / f"parte_{uf}_{mes}.parquet"
                    con.execute(f"COPY ({sql_recorte(m, p)}) TO '{parte}' (FORMAT parquet)")
                    partes.append(str(parte))
                    shutil.rmtree(tmp / f"{uf.strip()}_{p['ano']}{mes:02d}", ignore_errors=True)
            destino = RECORTES / f"{p['id']}.csv"
            lista = ", ".join(f"'{x}'" for x in partes)
            con.execute(f"COPY (SELECT * FROM read_parquet([{lista}])) TO '{destino}' (HEADER, DELIMITER ',')")
            p["status"], p["concluido_em"], p["arquivo"] = "feito", agora(), str(destino.relative_to(RAIZ))
        except Exception as e:  # um pedido ruim não trava os outros
            p["status"], p["concluido_em"], p["arquivo"] = "erro", agora(), str(e)[:300]
            log(f"recorte {p['id']} falhou: {e}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    gravar_pedidos(pedidos)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("modo", choices=["cubo", "consolidar", "recortes"])
    ap.add_argument("--ano", type=int, default=dt.date.today().year - 1)
    ap.add_argument("--uf", default="RS", help="UF ou lista separada por vírgula; ALL = todas")
    ap.add_argument("--meses", type=int, help="processa só os N primeiros meses (teste)")
    ap.add_argument("--tipo", default="AMB", choices=list(TIPOS))
    ap.add_argument("--cons", help="ZIP local do CONS (teste)")
    ap.add_argument("--det", help="ZIP local do DET (teste)")
    ap.add_argument("--max", type=int, default=3, help="máximo de recortes por execução")
    ap.add_argument("--limite", type=int, default=0, help="máximo de UF-meses por pedido (0 = sem limite)")
    a = ap.parse_args()
    if a.uf.upper() == "ALL":
        a.uf = ",".join(UFS)
    {"cubo": modo_cubo, "consolidar": modo_consolidar, "recortes": modo_recortes}[a.modo](a)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sair_com_erro(e)
