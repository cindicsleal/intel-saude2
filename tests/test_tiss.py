"""Testes offline com arquivos sintéticos no layout esperado.

Não substituem a 1a execução real: confirmam a lógica (agregação, trimestre isolado,
detecção de layout novo). Rodar: python -m pytest -q tests
"""
from __future__ import annotations

import gzip
import io
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parents[1]
import os  # noqa: E402
os.environ["DEPARA_SEM_DOWNLOAD"] = "1"  # testes nunca vão à internet


@pytest.fixture()
def repo(tmp_path):
    destino = tmp_path / "repo"
    shutil.copytree(RAIZ, destino, ignore=shutil.ignore_patterns("dados", "manifest", "estado", ".git", "__pycache__"))
    return destino


def zipar(pasta: Path, nome_zip: str, nome_csv: str, texto: str, cod="utf-8") -> Path:
    caminho = pasta / nome_zip
    with zipfile.ZipFile(caminho, "w") as z:
        z.writestr(nome_csv, texto.encode(cod))
    return caminho


def rodar(repo: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], cwd=repo, capture_output=True, text=True)


CONS = """ID_EVENTO_ATENCAO_SAUDE;UF_PRESTADOR;CD_MUNICIPIO_PRESTADOR;FAIXA_ETARIA;SEXO;ID_PLANO;PORTE;CD_MODALIDADE;NM_MODALIDADE;CBO;TIPO_CONSULTA;VL_TOTAL_INFORMADO;VL_TOTAL_PAGO_EVENTO;VL_TOTAL_GLOSA_EVENTO
E1;RS;431410;30 a 39;F;P1;Grande;1;Medicina de Grupo;225125;1;200,00;180,00;20,00
E2;RS;431410;40 a 49;M;P2;Médio;2;Cooperativa Médica;225125;1;150,00;150,00;0,00
E3;RS;431490;60 ou mais;F;P2;Médio;2;Cooperativa Médica;225250;2;1.000,00;900,00;100,00
"""
DET = """ID_EVENTO_ATENCAO_SAUDE;CD_TABELA_REFERENCIA;CD_PROCEDIMENTO;QT_ITEM_EVENTO_INFORMADO;QT_ITEM_EVENTO_PAGO;VL_ITEM_EVENTO_INFORMADO;VL_ITEM_EVENTO_PAGO
E1;22;10101012;1;1;200,00;180,00
E2;22;10101012;1;1;150,00;150,00
E3;22;40301630;2;2;600,00;500,00
E3;22;40901114;1;1;400,00;400,00
E3;22;10101012;1;1;0,00;0,00
"""


def test_tiss_cubo_e_consolidacao(repo, tmp_path):
    c = zipar(tmp_path, "RS_202501_AMB_CONS.zip", "RS_202501_AMB_CONS.csv", CONS)
    d = zipar(tmp_path, "RS_202501_AMB_DET.zip", "RS_202501_AMB_DET.csv", DET)
    r = rodar(repo, "scripts/tiss.py", "cubo", "--ano", "2025", "--uf", "RS", "--meses", "1",
              "--cons", str(c), "--det", str(d))
    assert r.returncode == 0, r.stdout + r.stderr
    r = rodar(repo, "scripts/tiss.py", "consolidar", "--ano", "2025")
    assert r.returncode == 0, r.stdout + r.stderr
    import duckdb
    base = repo / "saida/tiss/amb"
    proc = duckdb.sql(f"SELECT * FROM '{base}/tiss_amb_proc_2025.parquet'").df()
    consulta = proc[proc.procedimento == "10101012"]
    # 3 consultas pagas, uma com valor zero (pré-estabelecido): preço médio só com valor > 0
    assert consulta.qt_paga.sum() == 3
    assert consulta.vl_pago_com_valor.sum() / consulta.qt_paga_com_valor.sum() == 165.0
    assert set(proc.modalidade) == {"Medicina de Grupo", "Cooperativa Médica"}
    cbo = duckdb.sql(f"SELECT * FROM '{base}/tiss_amb_cbo_2025.parquet'").df()
    assert cbo.vl_total_glosa.sum() == 120.0 and cbo.eventos.sum() == 3
    mun = duckdb.sql(f"SELECT * FROM '{base}/tiss_amb_mun_2025.parquet'").df()
    assert set(mun.grupo_tuss) == {"101", "403", "409"}
    assert (repo / "dados/tratados/tiss/resumo_amb_2025.csv").exists()


def test_tiss_recorte_sql(repo, tmp_path):
    sys.path.insert(0, str(repo / "scripts"))
    import tiss
    c = zipar(tmp_path, "c.zip", "c.csv", CONS)
    d = zipar(tmp_path, "d.zip", "d.csv", DET)
    con = tiss.conexao(tmp_path)
    m = tiss.carregar_mes(con, tmp_path, "AMB", 2025, "RS", 1, str(c), str(d))
    p = {"dimensoes": "modalidade", "filtro_procedimento": "101", "filtro_grupo_tuss": "",
         "filtro_cbo": "", "filtro_municipio": "", "filtro_modalidade": ""}
    df = con.execute(tiss.sql_recorte(m, p)).df().set_index("modalidade")
    assert df.loc["Cooperativa Médica", "qt_paga"] == 2
    assert df.loc["Medicina de Grupo", "vl_pago"] == 180.0
    with pytest.raises(ValueError):
        tiss.sql_recorte(m, {**p, "dimensoes": "nome_paciente"})




# ------------------------------------------------------------------ categorias assistenciais (SIP)

def gravar_depara(repo):
    pasta = repo / "dados/tratados/sip"
    pasta.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([
        {"tuss": "10101012", "categoria_amb": "A.01", "item_amb": "A.01", "categoria_hosp": "A.01", "item_hosp": "A.01"},
        {"tuss": "40301630", "categoria_amb": "C", "item_amb": "C.02", "categoria_hosp": "C", "item_hosp": "C.02"},
    ]).to_csv(pasta / "depara_resolvido.csv", index=False)


CONS_CAT = """ID_EVENTO_ATENCAO_SAUDE;CD_MUNICIPIO_PRESTADOR;PORTE;NM_MODALIDADE;CBO;VL_TOTAL_PAGO_EVENTO;VL_TOTAL_GLOSA_EVENTO
E1;431410;Grande;Medicina de Grupo;225125;180,00;0
E2;431410;Grande;Medicina de Grupo;223605;100,00;0
E3;431410;Grande;Medicina de Grupo;225250;580,00;0
E4;431410;Grande;Medicina de Grupo;225250;40,00;0
"""
DET_CAT = """ID_EVENTO_ATENCAO_SAUDE;CD_TABELA_REFERENCIA;CD_PROCEDIMENTO;QT_ITEM_EVENTO_PAGO;VL_ITEM_EVENTO_PAGO
E1;22;10101012;1;180,00
E2;22;10101012;1;100,00
E3;22;40301630;1;500,00
E3;19;70000000;1;50,00
E3;22;99999999;1;30,00
E4;20;90000000;1;40,00
"""


def test_tiss_categorias(repo, tmp_path):
    gravar_depara(repo)
    c = zipar(tmp_path, "c.zip", "c.csv", CONS_CAT)
    d = zipar(tmp_path, "d.zip", "d.csv", DET_CAT)
    r = rodar(repo, "scripts/tiss.py", "cubo", "--ano", "2025", "--uf", "RS", "--meses", "1",
              "--cons", str(c), "--det", str(d))
    assert r.returncode == 0, r.stdout + r.stderr
    import duckdb
    cat = duckdb.sql(f"SELECT categoria, natureza, SUM(vl_pago) v FROM "
                     f"'{repo}/saida/tiss/amb/cat/ano=2025/*.parquet' GROUP BY ALL").df()
    v = cat.groupby("categoria")["v"].sum()
    assert v["A.01"] == 180          # consulta de médico
    assert v["B"] == 100             # consulta registrada por fisioterapeuta vai para outros ambulatoriais
    assert v["C"] == 580             # exame + material + código sem de-para herdam a categoria do evento
    assert v["H"] == 40              # evento só com medicamento, sem procedimento: demais despesas
    assert set(cat.loc[cat.categoria == "C", "natureza"]) == {"procedimento", "materiais e OPME"}
