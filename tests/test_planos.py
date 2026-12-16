"""R32 planos básicos, intermediários e premium: teste offline com arquivos sintéticos."""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture()
def repo(tmp_path):
    destino = tmp_path / "repo"
    shutil.copytree(RAIZ, destino, ignore=shutil.ignore_patterns("dados", "manifest", "saida", ".git", "__pycache__"))
    return destino


def rodar(repo, *args):
    return subprocess.run([sys.executable, "scripts/planos.py", *args], cwd=repo, capture_output=True, text=True)


def zipar(caminho: Path, texto: str):
    with zipfile.ZipFile(caminho, "w") as z:
        z.writestr(caminho.stem + ".csv", texto.encode("latin-1"))


def test_planos(repo, tmp_path):
    loc = tmp_path / "pda"
    loc.mkdir()
    cab = ("ID_PLANO;CD_PLANO;NM_PLANO;REGISTRO_OPERADORA;GR_MODALIDADE;CONTRATACAO;GR_CONTRATACAO;SGMT_ASSISTENCIAL;"
           "GR_SGMT_ASSISTENCIAL;DT_SITUACAO;SITUACAO_PLANO;ABRANGENCIA_COBERTURA;ACOMODACAO_HOSPITALAR;FATOR_MODERADOR;"
           "LIVRE_ESCOLHA;VIGENCIA_PLANO;DT_REGISTRO_PLANO")
    linhas = []
    for i in range(1, 21):
        linhas.append(";".join([str(i), f"P{i}", f"Plano {i}", "123", "Medicina de Grupo", "Coletivo Empresarial",
                                "Coletivo Empresarial", "Ambulatorial + Hospitalar com obstetrícia", "Médico-hospitalar",
                                "2020-01-01", "Ativo", "Nacional" if i > 15 else "Municipal",
                                "Individual" if i > 10 else "Coletiva", "Ausente" if i > 12 else "Coparticipação",
                                "Livre escolha com reembolso" if i == 20 else "Ausente", "Posterior à Lei",
                                f"{2000 + i}-03-01"]))
    linhas.append("21;P21;Amb;123;Medicina de Grupo;Individual ou Familiar;Individual ou Familiar;Ambulatorial;Médico-hospitalar;"
                  "2020-01-01;Ativo;Municipal;Não se aplica;Ausente;Ausente;Posterior à Lei;2010-01-01")
    linhas.append("22;P22;Odonto;123;Odontologia de Grupo;Individual ou Familiar;Individual ou Familiar;Exclusivamente Odontológico;"
                  "Odontológica;2020-01-01;Ativo;Municipal;Não se aplica;Ausente;Ausente;Posterior à Lei;2010-01-01")
    linhas.append("23;P23;Antigo;123;Medicina de Grupo;Individual ou Familiar;Individual ou Familiar;Ambulatorial + Hospitalar;"
                  "Médico-hospitalar;2020-01-01;Ativo;Municipal;Coletiva;Ausente;Ausente;Anterior à Lei;1995-01-01")
    (loc / "pda-008-caracteristicas_produtos_saude_suplementar.csv").write_text(cab + "\n" + "\n".join(linhas), encoding="utf-8")
    rede = ["ID_PLANO;ID_ESTABELECIMENTO_SAUDE"] + [f"{i};H{h}" for i in range(1, 21) for h in range(1, i + 1)]
    zipar(loc / "produtos_e_prestadores_hospitalares.zip", "\n".join(rede + ["1;H1"]))   # par repetido conta uma vez
    ntrp = ["ID_PLANO;CD_MUNICIPIO;SG_UF;DE_FAIXA_ETARIA;VL_COMERCIAL_MEDIO"]
    for i in range(1, 21):
        for mun in ("355030", "350950"):
            ntrp.append(f"{i};{mun};SP;29 a 33 anos;{i * 100},00")
            ntrp.append(f"{i};{mun};SP;59 anos ou mais;{i * 1000},00")
    zipar(loc / "202512.zip", "\n".join(ntrp))
    icb_cab = "ID_CMPT_MOVEL;CD_OPERADORA;CD_PLANO;SG_UF;DE_CONTRATACAO_PLANO;COBERTURA_ASSIST_PLAN;QT_BENEFICIARIO_ATIVO"
    for comp, ano_mes in (("202506", "2025_06"), ("202606", "2026_06")):
        ls = [icb_cab]
        for i in range(1, 21):
            q = 1000 if comp == "202506" or 9 <= i <= 16 else (1100 if i <= 8 else 900)
            ls.append(f"{comp};000123;P{i};SP;Coletivo empresarial;Médico-hospitalar;{q}")
        ls += [f"{comp};000123;PX;SP;Coletivo empresarial;Médico-hospitalar;50",
               f"{comp};000123;P21;SP;Individual ou familiar;Médico-hospitalar;{500 if comp == '202506' else 650}",
               f"{comp};000123;P22;SP;Individual ou familiar;Odontológico;777"]
        zipar(loc / f"pda-024-icb-SP-{ano_mes}.zip", "\n".join(ls))

    for args in (["produtos"], ["rede"], ["precos", "--semestre", "202512"], ["beneficiarios", "--competencia", "202506"],
                 ["beneficiarios", "--competencia", "202606"]):
        r = rodar(repo, *args, "--local", str(loc))
        assert r.returncode == 0, (args, r.stdout + r.stderr)
    for args in (["classificar"], ["evolucao"]):
        r = rodar(repo, *args)
        assert r.returncode == 0, (args, r.stdout + r.stderr)

    t = pd.read_parquet(repo / "saida/tiers_202512.parquet").set_index("cd_plano")
    assert "P22" not in t.index                                               # odonto fora
    assert t.loc["P21", "tier_final"] == "ambulatorial" and pd.isna(t.loc["P21", "tier_preco"])
    assert t.loc["P23", "tier_atributos"] == "anterior à Lei"
    attr = t["tier_atributos"]
    assert set(attr[[f"P{i}" for i in range(1, 13)]]) == {"básico"}
    assert set(attr[[f"P{i}" for i in range(13, 20)]]) == {"intermediário"} and attr["P20"] == "premium"
    pr = t["tier_preco"]
    assert set(pr[[f"P{i}" for i in range(1, 9)]]) == {"básico"} and set(pr[[f"P{i}" for i in range(17, 21)]]) == {"premium"}
    assert t.loc["P5", "vcm_referencia"] == 500.0                            # faixa de referência, não a de 59+
    c = pd.read_csv(repo / "dados/tratados/planos/concordancia_preco_atributos.csv").iloc[0]
    assert c["concordancia_pct"] == 65.0
    cr = pd.read_csv(repo / "dados/tratados/planos/crescimento_tiers.csv")
    todas = cr[cr.contratacao_grupo == "todas"].set_index("tier")
    assert todas.loc["básico", "variacao_pct"] == 10.0 and todas.loc["premium", "variacao_pct"] == -10.0
    assert todas.loc["básico", "crescimento_anual_pct"] == 10.0 and todas.loc["intermediário", "variacao_pct"] == 0.0
    assert todas.loc["sem correspondência", "benef_fim"] == 50                # odonto fora; plano desconhecido aparece
    assert todas.loc["ambulatorial", "variacao_pct"] == 30.0                  # 500 -> 650
    ind = cr[cr.contratacao_grupo == "individual ou familiar"].set_index("tier")
    assert ind.loc["ambulatorial", "benef_fim"] == 650
    ev = pd.read_csv(repo / "dados/tratados/planos/evolucao_tiers_total.csv", dtype={"competencia": str})
    assert ev[ev.competencia == "202606"]["beneficiarios"].sum() == 8800 + 8000 + 3600 + 50 + 650
    assert (repo / "dados/tratados/planos/dominio_acomodacao.csv").exists()
