"""R19 SIA: teste offline com DBF sintético (layout do arquivo PA descomprimido)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parents[1]
UFS = ["AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI",
       "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO"]


@pytest.fixture()
def repo(tmp_path):
    destino = tmp_path / "repo"
    shutil.copytree(RAIZ, destino, ignore=shutil.ignore_patterns("dados", "manifest", "saida", ".git", "__pycache__"))
    return destino


def escrever_dbf(caminho, campos, linhas, apagados=()):
    """DBF mínimo (todos os campos texto), no formato dos arquivos do DATASUS depois de descomprimidos."""
    import struct
    tams = {c: max([len(c)] + [len(str(l[i])) for l in linhas]) for i, c in enumerate(campos)}
    tam_reg, tam_cab = 1 + sum(tams.values()), 32 + 32 * len(campos) + 1
    with open(caminho, "wb") as f:
        f.write(struct.pack("<BBBBIHH20x", 3, 126, 1, 1, len(linhas), tam_cab, tam_reg))
        for c in campos:
            f.write(c.encode().ljust(11, b"\0") + b"C" + b"\0" * 4 + bytes([tams[c], 0]) + b"\0" * 14)
        f.write(b"\r")
        for k, l in enumerate(linhas):
            f.write(b"*" if k in apagados else b" ")
            for i, c in enumerate(campos):
                f.write(str(l[i]).encode("latin-1").ljust(tams[c]))
        f.write(b"\x1a")


def test_sia_cubo_e_consolidacao(repo, tmp_path):
    loc = tmp_path / "sia"
    loc.mkdir()
    campos = ["PA_UFMUN", "PA_MUNPCN", "PA_PROC_ID", "PA_NAT_JUR", "PA_NIVCPL", "PA_DOCORIG", "PA_QTDAPR", "PA_VALAPR"]
    # SP em duas partes (a, b), como no FTP; uma linha apagada não pode contar
    escrever_dbf(loc / "PASP2509a.dbf", campos, [
        ("355030", "999999", "0202010503", "2062", "2", "C", "100", "180.00"),       # exame, privado, consolidado
        ("355030", "350950", "0301010072", "2062", "2", "I", "3", "30.00"),    # consulta, paciente de Campinas
        ("355030", "355030", "0301010072", "1023", "2", "I", "9", "90.00")], apagados={2})
    escrever_dbf(loc / "PASP2509b.dbf", campos, [("355030", "355030", "0301010072", "1023", "2", "I", "5", "50.00")])
    for uf in UFS:
        if uf != "SP":
            escrever_dbf(loc / f"PA{uf}2509.dbf", campos, [("120040", "", "0101010010", "1023", "1", "C", "1", "0")])
    r = subprocess.run([sys.executable, "scripts/sia.py", "ultima", "--local", str(loc)], cwd=repo,
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip().endswith("202509"), r.stdout + r.stderr
    for uf in ("SP", "AC"):
        r = subprocess.run([sys.executable, "scripts/sia.py", "cubo", "--comp", "202509", "--uf", uf, "--local", str(loc)],
                           cwd=repo, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([sys.executable, "scripts/sia.py", "consolidar", "--comp", "202509"], cwd=repo,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    df = pd.read_parquet(repo / "saida/sia_202509.parquet")
    sp = df[df.cd_municipio_6 == "355030"]
    cons = sp[sp.subgrupo == "0301"].groupby("natureza")[["qtd_aprovada", "qtd_paciente_de_fora"]].sum()
    assert cons.loc["privado com fins lucrativos", "qtd_aprovada"] == 3
    assert cons.loc["privado com fins lucrativos", "qtd_paciente_de_fora"] == 3
    assert cons.loc["público", "qtd_aprovada"] == 5                       # a linha apagada (9) ficou fora
    assert sp.loc[sp.subgrupo == "0202", "valor_aprovado"].sum() == 180
    consolidado = sp[sp.subgrupo == "0202"]                               # 999999 = não informado
    assert consolidado["qtd_paciente_de_fora"].sum() == 0 and consolidado["qtd_com_municipio_paciente"].sum() == 0
    assert sp["qtd_com_municipio_paciente"].sum() == 8
    res = pd.read_csv(repo / "dados/tratados/sia/resumo_202509.csv", dtype={"uf": str, "grupo": str})
    assert set(res.uf) == {"35", "12"}


def test_rais(repo, tmp_path):
    loc = tmp_path / "rais"
    loc.mkdir()
    cab = ("Bairros SP;CBO Ocupação 2002;CNAE 2.0 Subclasse;Vl Remun Dezembro Nom;Qtd Hora Contr;"
           "Vínculo Ativo 31/12;Município;Natureza Jurídica;Sexo Trabalhador;Idade\n")
    linhas = []
    for i in range(40):  # 40 anestesistas em SP: 20 h/semana, remuneração variando
        linhas.append(f"0;225151;8610101;{12000 + 100 * i},00;20;1;355030;2062;1;40")
    linhas.append("0;225151;8610101;99999,00;20;0;355030;2062;1;40")      # inativo em 31/12: fora
    linhas.append("0;411005;4711302;3000,00;44;1;355030;2062;2;30")        # fora da saúde
    linhas += [f"0;225125;8630503;{8000 + 50 * i},00;40;1;431490;1023;2;35" for i in range(35)]
    (loc / "RAIS_VINC_PUB_SP.txt").write_text(cab + "\n".join(linhas) + "\n", encoding="latin-1")
    (loc / "RAIS_ESTAB_PUB.txt").write_text(
        "CNAE 2.0 Subclasse;Município;Qtd Vínculos Ativos;Tamanho Estabelecimento;Natureza Jurídica\n"
        "8630503;355030;12;4;2062\n8630503;355030;3;2;4000\n4711302;355030;50;6;2062\n", encoding="latin-1")
    r = subprocess.run([sys.executable, "scripts/rais.py", "listar", "--ano", "2025", "--local", str(loc)],
                       cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0 and "RAIS_VINC_PUB_SP.txt" in r.stdout, r.stdout + r.stderr
    for nome in ("RAIS_VINC_PUB_SP.txt", "RAIS_ESTAB_PUB.txt"):
        r = subprocess.run([sys.executable, "scripts/rais.py", "arquivo", "--ano", "2025", "--nome", nome,
                            "--local", str(loc)], cwd=repo, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([sys.executable, "scripts/rais.py", "consolidar", "--ano", "2025"], cwd=repo,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    res = pd.read_csv(repo / "dados/tratados/rais/resumo_cbo_2025.csv", dtype={"cbo": str, "recorte": str})
    an = res[(res.recorte == "BR") & (res.cbo == "225151")].iloc[0]
    assert an["vinculos"] == 40 and an["ocupacao"] == "Médico anestesiologista"
    assert an["mediana_remun_hora"] == round(13950 / (20 * 52 / 12), 2)
    assert "411005" not in set(res.cbo)
    med = pd.read_csv(repo / "dados/tratados/rais/medicos_2025.csv").iloc[0]
    assert med["vinculos_medicos"] == 75 and med["pct_medico_clinico"] == round(100 * 35 / 75, 1)
    est = pd.read_csv(repo / "dados/tratados/rais/estab_saude_2025.csv", dtype={"cnae": str})
    assert est["estabelecimentos"].sum() == 2 and est["vinculos"].sum() == 15
