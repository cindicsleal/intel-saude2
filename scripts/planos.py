"""R32 — Planos básicos, intermediários e premium: classificação dos produtos da ANS e evolução dos beneficiários.

Pergunta: os planos básicos e os premium crescem no mesmo ritmo? Em que tipo de contratação e em que UF?

Bases (ANS, Portal de Dados Abertos; pastas verificadas em 16/12/2026):
  caracteristicas_produtos_saude_suplementar-008/pda-008-caracteristicas_produtos_saude_suplementar.csv
      um registro por plano (ID_PLANO; cerca de 166 mil planos, ativos e cancelados), atualizado todo dia:
      operadora, código do plano, contratação, segmentação, abrangência, acomodação, fator moderador,
      situação e datas. Cabeçalho começa com ID_PLANO;CD_PLANO;NM_PLANO;REGISTRO_OPERADORA;...;
      SGMT_ASSISTENCIAL;GR_SGMT_ASSISTENCIAL;... Os demais nomes não foram vistos daqui (dicionário em .ods):
      as colunas são achadas por trecho do nome e a rotina para mostrando as colunas se faltar alguma.
  valor_comercial_medio_por_municipio_NTRP-054/AAAAMM.zip  semestral desde 201406 (cerca de 300 a 450 MB):
      valor comercial médio da Nota Técnica de Registro de Produto, por plano, município e faixa etária.
  produtos_e_prestadores_hospitalares/produtos_e_prestadores_hospitalares.zip  (2,1 GB): hospitais da rede de
      cada plano.
  informacoes_consolidadas_de_beneficiarios-024/AAAAMM/pda-024-icb-UF-AAAA_MM.zip  mensal desde 202105:
      beneficiários por operadora, plano (CD_PLANO), município e perfil.

Regra de classificação (config/planos_criterios.csv; regra deste sistema, não da ANS, que não classifica
planos em básico, intermediário e premium):
  Planos médico-hospitalares com internação recebem básico, intermediário ou premium. Plano só ambulatorial
  (consultas, exames e terapias, sem internação) é o quarto tier, "ambulatorial", acompanhado à parte porque
  não tem acomodação nem rede hospitalar e custa bem menos. Odontológico fica fora; plano anterior à
  Lei 9.656/1998 fica como "anterior à Lei".
  1. Por preço (principal, quando há NTRP no semestre): valor comercial médio na faixa etária de referência,
     mediana dos municípios da UF; percentil dentro do grupo UF × segmentação × tipo de contratação; até o
     percentil 40 = básico, acima do 80 = premium.
  2. Por atributos (sempre): pontos por quarto individual, abrangência, ausência de fator moderador, livre
     escolha e rede hospitalar ampla; 3 pontos ou mais = premium, até 1 = básico.
  Final = preço quando existe; senão atributos. As duas leituras saem lado a lado, com a concordância.

Modos (todos gravam em saida/ e um resumo em dados/tratados/planos/):
  produtos                 baixa o pda-008 e grava produtos.parquet e a oferta de planos por ano
  rede                     conta hospitais da rede por plano (rede_plano.parquet)
  precos --semestre AAAAMM valor comercial de referência por plano e UF (precos_AAAAMM.parquet)
  classificar              junta tudo e grava tiers_AAAAMM.parquet por semestre de preço disponível
  beneficiarios --competencia AAAAMM   beneficiários por operadora, plano, UF e contratação
  evolucao                 junta beneficiários e tiers: evolução, crescimento e concordância

Uso local (testes): cada modo aceita --local pasta_com_os_arquivos.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd

from common import (codificacao_arquivo, DADOS, PDA, RAIZ, LayoutMudou, abrir_csv_do_zip, baixar, listar, log, normalizar, numero_br,
                    pasta_temp, registrar, sair_com_erro)

SAIDA = RAIZ / "saida"
RESUMO = DADOS / "planos"
URL_PROD = PDA + "caracteristicas_produtos_saude_suplementar-008/pda-008-caracteristicas_produtos_saude_suplementar.csv"
SIGLA_UF = {"11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO", "21": "MA", "22": "PI",
            "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL", "28": "SE", "29": "BA", "31": "MG", "32": "ES",
            "33": "RJ", "35": "SP", "41": "PR", "42": "SC", "43": "RS", "50": "MS", "51": "MT", "52": "GO", "53": "DF"}
URL_NTRP = PDA + "valor_comercial_medio_por_municipio_NTRP-054/"
URL_REDE = PDA + "produtos_e_prestadores_hospitalares/produtos_e_prestadores_hospitalares.zip"
URL_ICB = PDA + "informacoes_consolidadas_de_beneficiarios-024/"
TIERS = ["básico", "intermediário", "premium"]  # "ambulatorial" é o 4º tier, fora da régua de preço e pontos

PROD = {"id_plano": ["ID_PLANO"], "cd_plano": ["CD_PLANO"], "registro": ["REGISTRO_OPERADORA", "CD_OPERADORA"],
        "contratacao": ["GR_CONTRATACAO", "CONTRATACAO"], "segmentacao": ["GR_SGMT_ASSISTENCIAL", "SGMT_ASSISTENCIAL"],
        "segmentacao_detalhe": ["SGMT_ASSISTENCIAL"], "abrangencia": ["ABRANG"], "acomodacao": ["ACOMOD"],
        "situacao": ["SITUACAO"], "fator_moderador": ["FATOR_MODERADOR", "MODERADOR"], "livre_escolha": ["LIVRE"],
        "vigencia": ["VIGENCIA"], "dt_registro": ["DT_REGISTRO"], "dt_situacao": ["DT_SITUACAO"],
        "modalidade": ["GR_MODALIDADE", "MODALIDADE"], "porte": ["PORTE"]}
PROD_OBRIG = ["id_plano", "cd_plano", "registro", "contratacao", "segmentacao", "abrangencia", "acomodacao", "situacao"]
ICB = {"competencia": ["ID_CMPT_MOVEL", "CMPT"], "registro": ["CD_OPERADORA"], "cd_plano": ["CD_PLANO"],
       "uf": ["SG_UF"], "contratacao": ["DE_CONTRATACAO_PLANO", "CONTRATACAO"], "cobertura": ["COBERTURA_ASSIST"],
       "beneficiarios": ["QT_BENEFICIARIO_ATIVO"]}


def achar(colunas, esperado: dict, obrig: list[str], origem: str) -> dict[str, str]:
    """Campo lógico -> coluna real: nome exato primeiro, depois trecho do nome (sem acento, maiúsculas)."""
    norm = {c: normalizar(c).upper() for c in colunas}
    mapa = {}
    for k, alts in esperado.items():
        exato = next((c for a in alts for c, n in norm.items() if n == normalizar(a).upper()), None)
        trecho = next((c for a in alts for c, n in norm.items() if normalizar(a).upper() in n
                       and (k.startswith("dt_") or not n.startswith("DT"))), None)
        if exato or trecho:
            mapa[k] = exato or trecho
    falta = [k for k in obrig if k not in mapa]
    if falta:
        raise LayoutMudou(f"{origem}: não achei {falta}. Colunas presentes: {list(colunas)}")
    return mapa


def criterios() -> dict:
    c = pd.read_csv(RAIZ / "config" / "planos_criterios.csv", dtype=str).set_index("criterio")["valor"]
    return {k: (v if k.endswith("regex") else float(v)) for k, v in c.items()}


def reg(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lstrip("0")


def ler_csv(caminho: Path, **kw) -> pd.DataFrame:
    cod = codificacao_arquivo(caminho)
    with open(caminho, encoding=cod) as f:
        linha = f.readline()
    return pd.read_csv(caminho, sep=";" if linha.count(";") >= linha.count(",") else ",", encoding=cod,
                       dtype=str, keep_default_na=False, **kw)


# ---------------------------------------------------------------- produtos
def modo_produtos(local: Path | None) -> None:
    if local:
        caminho = local / Path(URL_PROD).name
    else:
        caminho = pasta_temp() / Path(URL_PROD).name
        meta = baixar(URL_PROD, caminho)
    df = ler_csv(caminho)
    m = achar(df.columns, PROD, PROD_OBRIG, "pda-008")
    p = pd.DataFrame({k: df[v] for k, v in m.items()})
    p["registro"] = reg(p["registro"])
    p["cd_plano"] = p["cd_plano"].str.strip()
    if p["id_plano"].duplicated().any():
        raise LayoutMudou("pda-008: ID_PLANO repetido")
    SAIDA.mkdir(exist_ok=True)
    p.to_parquet(SAIDA / "produtos.parquet", index=False)
    if not local:
        registrar("R32_produtos", meta, len(p), "saida/produtos.parquet")
    # oferta: planos registrados por ano, por segmentação, contratação, acomodação e abrangência
    RESUMO.mkdir(parents=True, exist_ok=True)
    if "dt_registro" in p:
        ano = pd.to_datetime(p["dt_registro"], errors="coerce").dt.year
        p.assign(ano_registro=ano).groupby(["ano_registro", "segmentacao", "contratacao", "acomodacao", "abrangencia"],
                                            dropna=False).size().rename("planos_registrados").reset_index() \
            .to_csv(RESUMO / "oferta_planos_por_ano.csv", index=False)
    for col in ("segmentacao", "contratacao", "acomodacao", "abrangencia", "situacao", "fator_moderador",
                "livre_escolha", "vigencia"):
        if col in p:  # domínio de cada campo, para conferir as regras na 1ª execução
            p[col].value_counts().rename_axis("valor").rename("planos").reset_index() \
                .to_csv(RESUMO / f"dominio_{col}.csv", index=False)
    log(f"produtos: {len(p):,} planos; colunas usadas {m}")


# ---------------------------------------------------------------- rede
def modo_rede(local: Path | None) -> None:
    caminho = (local / Path(URL_REDE).name) if local else pasta_temp() / Path(URL_REDE).name
    if not local:
        meta = baixar(URL_REDE, caminho)
    fluxo, sep, nome = abrir_csv_do_zip(caminho)
    cab = pd.read_csv(fluxo, sep=sep, nrows=0, dtype=str).columns
    m = achar(cab, {"id_plano": ["ID_PLANO"], "hospital": ["ID_ESTABELECIMENTO", "CD_CNES", "CNES"]},
              ["id_plano", "hospital"], nome)
    fluxo, sep, nome = abrir_csv_do_zip(caminho)
    pares = []
    for b in pd.read_csv(fluxo, sep=sep, dtype=str, usecols=list(m.values()), chunksize=2_000_000, keep_default_na=False):
        pares.append(b.drop_duplicates())
    r = pd.concat(pares).drop_duplicates().rename(columns={v: k for k, v in m.items()})
    out = r.groupby("id_plano")["hospital"].nunique().rename("hospitais_rede").reset_index()
    SAIDA.mkdir(exist_ok=True)
    out.to_parquet(SAIDA / "rede_plano.parquet", index=False)
    if not local:
        registrar("R32_rede", meta, len(r), "saida/rede_plano.parquet")
    log(f"rede: {len(out):,} planos com rede hospitalar informada")


# ---------------------------------------------------------------- preços
def modo_precos(semestre: str, local: Path | None) -> None:
    c = criterios()
    caminho = (local / f"{semestre}.zip") if local else pasta_temp() / f"{semestre}.zip"
    if not local:
        meta = baixar(URL_NTRP + f"{semestre}.zip", caminho)
    fluxo, sep, nome = abrir_csv_do_zip(caminho)
    cab = pd.read_csv(fluxo, sep=sep, nrows=0, dtype=str).columns
    m = achar(cab, {"id_plano": ["ID_PLANO"], "uf": ["SG_UF", "UF"], "municipio": ["CD_MUNICIPIO", "MUNICIPIO"],
                    "faixa": ["FAIXA"], "valor": ["VL_COMERCIAL", "VALOR_COMERCIAL", "VL_MEDIO", "VCM"]},
              ["id_plano", "valor"], nome)
    if "uf" not in m and "municipio" not in m:
        raise LayoutMudou(f"{nome}: sem UF nem município. Colunas: {list(cab)}")
    fluxo, sep, nome = abrir_csv_do_zip(caminho)
    partes = []
    for b in pd.read_csv(fluxo, sep=sep, dtype=str, usecols=list(m.values()), chunksize=1_000_000, keep_default_na=False):
        b = b.rename(columns={v: k for k, v in m.items()})
        if "faixa" in b:
            cod = b["faixa"].str.strip().str.lstrip("0")  # layout real: só o código, de 1 a 10 (4 = 29 a 33 anos)
            b = b[(cod == str(int(c["faixa_referencia_codigo"]))) |
                  b["faixa"].str.contains(c["faixa_referencia_regex"], case=False, regex=True)]
        if "uf" not in b:  # município IBGE: 2 primeiros dígitos = UF
            b["uf"] = b["municipio"].str[:2].map(SIGLA_UF)
        b["valor"] = numero_br(b["valor"])
        partes.append(b[["id_plano", "uf", "valor"]].dropna())
    v = pd.concat(partes)
    if v.empty:
        raise LayoutMudou(f"{nome}: nenhum valor na faixa de referência '{c['faixa_referencia_regex']}'")
    out = v.groupby(["id_plano", "uf"], as_index=False)["valor"].median().rename(columns={"valor": "vcm_referencia"})
    SAIDA.mkdir(exist_ok=True)
    out.to_parquet(SAIDA / f"precos_{semestre}.parquet", index=False)
    if not local:
        registrar("R32_precos", meta, len(v), f"saida/precos_{semestre}.parquet")
    log(f"preços {semestre}: {out['id_plano'].nunique():,} planos em {out['uf'].nunique()} UFs")


# ---------------------------------------------------------------- classificar
def tem(s: pd.Series, padrao: str) -> pd.Series:
    return s.fillna("").astype(str).str.contains(padrao, case=False, regex=True)


def medico(p: pd.DataFrame) -> pd.Series:
    return tem(p["segmentacao"], r"m[eé]dico|hospitalar|ambulatorial") & ~tem(p["segmentacao"], "odont")


def elegivel(p: pd.DataFrame) -> pd.Series:
    """Médico-hospitalar com internação (não ambulatorial puro, não odontológico)."""
    seg = p.get("segmentacao_detalhe", p["segmentacao"])
    return medico(p) & tem(seg, "hospital|refer[eê]ncia")


def so_ambulatorial(p: pd.DataFrame) -> pd.Series:
    """Quarto tier: médico, sem internação (segmentação ambulatorial pura)."""
    seg = p.get("segmentacao_detalhe", p["segmentacao"])
    return medico(p) & tem(seg, "ambulatorial") & ~tem(seg, "hospital|refer[eê]ncia|odont")


def tier_atributos(p: pd.DataFrame, c: dict) -> pd.DataFrame:
    pts = (tem(p["acomodacao"], r"individual|apartamento") * c["pontos_acomodacao_individual"]
           + tem(p["abrangencia"], "nacional") * c["pontos_abrangencia_nacional"]
           + (tem(p["abrangencia"], r"estadual|grupo de estados") & ~tem(p["abrangencia"], "nacional"))
           * c["pontos_abrangencia_estadual"])
    if "fator_moderador" in p:
        pts = pts + tem(p["fator_moderador"], r"ausente|^n[aã]o|sem ") * c["pontos_sem_fator_moderador"]
    if "livre_escolha" in p:
        pts = pts + (~tem(p["livre_escolha"], r"ausente|^n[aã]o|n[aã]o se aplica") & (p["livre_escolha"] != "")) \
            * c["pontos_livre_escolha"]
    if "hospitais_rede" in p:
        grupo = p.groupby(["segmentacao", "abrangencia"])["hospitais_rede"]
        corte = grupo.transform(lambda s: s.quantile(c["rede_ampla_percentil"]))
        pts = pts + ((p["hospitais_rede"] > corte) & p["hospitais_rede"].notna()) * c["pontos_rede_ampla"]
    p = p.assign(pontos_atributos=pts)
    p["tier_atributos"] = np.select([pts >= c["score_premium_min"], pts <= c["score_basico_max"]],
                                    ["premium", "básico"], "intermediário")
    return p


def tier_preco(pr: pd.DataFrame, p: pd.DataFrame, c: dict) -> pd.DataFrame:
    x = pr.merge(p[["id_plano", "segmentacao", "contratacao"]], on="id_plano")
    x["percentil_preco"] = x.groupby(["uf", "segmentacao", "contratacao"])["vcm_referencia"].rank(pct=True)
    x["tier_preco"] = np.select([x["percentil_preco"] <= c["corte_basico_percentil"],
                                 x["percentil_preco"] > c["corte_premium_percentil"]], ["básico", "premium"], "intermediário")
    n = x.groupby(["uf", "segmentacao", "contratacao"])["id_plano"].transform("size")
    x.loc[n < 10, "tier_preco"] = None  # grupo pequeno demais para percentil
    return x[["id_plano", "uf", "vcm_referencia", "percentil_preco", "tier_preco"]]


def modo_classificar(local: Path | None) -> None:
    base = local or SAIDA
    c = criterios()
    todos = pd.read_parquet(base / "produtos.parquet")
    p = todos[elegivel(todos)].copy()
    if (base / "rede_plano.parquet").exists():
        p = p.merge(pd.read_parquet(base / "rede_plano.parquet"), on="id_plano", how="left")
    hosp_ids = set(p["id_plano"])
    p = tier_atributos(p, c)
    amb = todos[so_ambulatorial(todos)].assign(pontos_atributos=np.nan, tier_atributos="ambulatorial")
    p = pd.concat([p, amb], ignore_index=True)
    if "vigencia" in p:
        p.loc[tem(p["vigencia"], r"anterior|n[aã]o regulamentad"), "tier_atributos"] = "anterior à Lei"
    semestres = sorted(f.stem.split("_")[1] for f in base.glob("precos_*.parquet")) or ["sem_preco"]
    SAIDA.mkdir(exist_ok=True)
    RESUMO.mkdir(parents=True, exist_ok=True)
    conc = []
    for sem in semestres:
        cols = ["id_plano", "registro", "cd_plano", "contratacao", "segmentacao", "abrangencia", "acomodacao",
                "pontos_atributos", "tier_atributos"]
        if sem == "sem_preco":
            t = p[cols].assign(uf=None, vcm_referencia=np.nan, percentil_preco=np.nan, tier_preco=None)
        else:
            pr = pd.read_parquet(base / f"precos_{sem}.parquet")
            pr = pr[pr["id_plano"].isin(hosp_ids)]  # régua de preço só entre planos com internação
            t = p[cols].merge(tier_preco(pr, p[p["id_plano"].isin(hosp_ids)], c), on="id_plano", how="left")
        t["tier_final"] = t["tier_preco"].where(t["tier_preco"].notna(), t["tier_atributos"])
        t["origem_tier"] = np.where(t["tier_preco"].notna(), "preço", "atributos")
        t.to_parquet(SAIDA / f"tiers_{sem}.parquet", index=False)
        ok = t.dropna(subset=["tier_preco"])
        ok = ok[ok["tier_atributos"].isin(TIERS)]
        if len(ok):
            tab = pd.crosstab(ok["tier_preco"], ok["tier_atributos"])
            conc.append({"semestre": sem, "planos_uf_com_as_duas": len(ok),
                         "concordancia_pct": round(100 * (ok["tier_preco"] == ok["tier_atributos"]).mean(), 1),
                         "premium_preco_que_atributo_chama_basico": int(tab.get("básico", pd.Series()).get("premium", 0))})
    if conc:
        pd.DataFrame(conc).to_csv(RESUMO / "concordancia_preco_atributos.csv", index=False)
    p.groupby(["tier_atributos", "contratacao"]).size().rename("planos").reset_index() \
        .to_csv(RESUMO / "planos_por_tier_atributos.csv", index=False)
    log(f"classificar: {len(hosp_ids):,} planos com internação e {len(amb):,} só ambulatoriais; semestres de preço {semestres}")


# ---------------------------------------------------------------- beneficiários
def modo_beneficiarios(comp: str, local: Path | None) -> None:
    if local:
        zips = sorted(local.glob(f"*{comp[:4]}_{comp[4:]}*.zip"))
    else:
        nomes = [n for n in listar(f"{URL_ICB}{comp}/") if n.lower().endswith(".zip")]
        if not nomes:
            raise LayoutMudou(f"nenhum ZIP em {URL_ICB}{comp}/")
        zips = []
        for n in nomes:
            d = pasta_temp() / n
            registrar("R32_beneficiarios", baixar(f"{URL_ICB}{comp}/{n}", d), 0, f"saida/benef_{comp}.parquet")
            zips.append(d)
    partes = []
    for z in zips:
        fluxo, sep, nome = abrir_csv_do_zip(z)
        cab = pd.read_csv(fluxo, sep=sep, nrows=0, dtype=str).columns
        m = achar(cab, ICB, list(ICB), nome)
        fluxo, sep, nome = abrir_csv_do_zip(z)
        for b in pd.read_csv(fluxo, sep=sep, dtype=str, usecols=list(m.values()), chunksize=500_000, keep_default_na=False):
            b = b.rename(columns={v: k for k, v in m.items()})
            b["beneficiarios"] = numero_br(b["beneficiarios"]).fillna(0)
            partes.append(b.groupby(["registro", "cd_plano", "uf", "contratacao", "cobertura"], as_index=False)["beneficiarios"].sum())
        if not local:
            z.unlink(missing_ok=True)
    out = pd.concat(partes).groupby(["registro", "cd_plano", "uf", "contratacao", "cobertura"], as_index=False)["beneficiarios"].sum()
    out["registro"], out["competencia"] = reg(out["registro"]), comp
    SAIDA.mkdir(exist_ok=True)
    out.to_parquet(SAIDA / f"benef_{comp}.parquet", index=False)
    log(f"beneficiários {comp}: {out['beneficiarios'].sum():,.0f} em {len(out):,} linhas plano × UF")


# ---------------------------------------------------------------- evolução
def semestre_de(comp: str, disponiveis: list[str]) -> str:
    """Semestre de preço da competência (06 ou 12 anterior ou igual); se não houver, o mais antigo disponível."""
    ant = [s for s in disponiveis if s <= comp]
    return ant[-1] if ant else disponiveis[0]


def grupo_contratacao(s: pd.Series) -> pd.Series:
    t = s.fillna("").str.lower()
    return np.select([t.str.contains("individual|familiar"), t.str.contains("ades"), t.str.contains("empres")],
                     ["individual ou familiar", "coletivo por adesão", "coletivo empresarial"], "outros")


def modo_evolucao(local: Path | None) -> None:
    base = local or SAIDA
    tiers = {f.stem.split("_", 1)[1]: pd.read_parquet(f) for f in sorted(base.glob("tiers_*.parquet"))}
    if not tiers:
        raise LayoutMudou("nenhum tiers_*.parquet: rode o modo classificar")
    sems = sorted(k for k in tiers if k != "sem_preco") or ["sem_preco"]
    linhas = []
    for f in sorted(base.glob("benef_*.parquet")):
        b = pd.read_parquet(f)
        b = b[~tem(b["cobertura"], "odont")]
        comp = f.stem.split("_")[1]
        t = tiers[semestre_de(comp, sems)] if sems != ["sem_preco"] else tiers["sem_preco"]
        t_uf = t.dropna(subset=["uf"])[["registro", "cd_plano", "uf", "tier_final", "origem_tier"]] if "uf" in t else None
        t_pl = t[["registro", "cd_plano", "tier_atributos"]].drop_duplicates()
        dup = t_pl.duplicated(["registro", "cd_plano"]).sum()
        if dup:
            log(f"{comp}: {dup} códigos de plano repetidos na mesma operadora com tiers diferentes; ficou o primeiro")
        t_pl = t_pl.drop_duplicates(["registro", "cd_plano"])
        x = b.merge(t_pl, on=["registro", "cd_plano"], how="left")
        if t_uf is not None and len(t_uf):
            x = x.merge(t_uf.drop_duplicates(["registro", "cd_plano", "uf"]), on=["registro", "cd_plano", "uf"], how="left")
            x["tier"] = x["tier_final"].where(x["tier_final"].notna(), x["tier_atributos"])
            x["origem"] = x["origem_tier"].where(x["tier_final"].notna(), "atributos")
        else:
            x["tier"], x["origem"] = x["tier_atributos"], "atributos"
        x["tier"] = x["tier"].fillna("sem correspondência")
        x["origem"] = x["origem"].where(x["tier"] != "sem correspondência", "nenhuma")
        x["contratacao_grupo"] = grupo_contratacao(x["contratacao"])
        for rec, g in (("Brasil", x.assign(recorte="BR")), ("UF", x.assign(recorte=x["uf"]))):
            linhas.append(g.groupby(["recorte", "contratacao_grupo", "tier", "origem"], as_index=False)["beneficiarios"]
                          .sum().assign(competencia=comp, nivel=rec))
    if not linhas:
        raise LayoutMudou("nenhum benef_*.parquet: rode o modo beneficiarios")
    ev = pd.concat(linhas)
    RESUMO.mkdir(parents=True, exist_ok=True)
    ev.to_csv(RESUMO / "evolucao_detalhe.csv", index=False)
    # série principal: Brasil, médico-hospitalar com internação, por tier (todas as origens somadas)
    br = ev[ev["nivel"] == "Brasil"].groupby(["competencia", "contratacao_grupo", "tier"], as_index=False)["beneficiarios"].sum()
    tot = br.groupby(["competencia", "contratacao_grupo"])["beneficiarios"].transform("sum")
    br["participacao_pct"] = (100 * br["beneficiarios"] / tot).round(1)
    br.to_csv(RESUMO / "evolucao_tiers_brasil.csv", index=False)
    todas = br.groupby(["competencia", "tier"], as_index=False)["beneficiarios"].sum()
    todas["participacao_pct"] = (100 * todas["beneficiarios"] / todas.groupby("competencia")["beneficiarios"].transform("sum")).round(1)
    todas.to_csv(RESUMO / "evolucao_tiers_total.csv", index=False)
    comps = sorted(todas["competencia"].unique())
    if len(comps) >= 2:
        a, z = comps[0], comps[-1]
        anos = (int(z[:4]) + int(z[4:]) / 12) - (int(a[:4]) + int(a[4:]) / 12)
        cr = []
        for (cg, tier), g in pd.concat([br, todas.assign(contratacao_grupo="todas")]).groupby(["contratacao_grupo", "tier"]):
            s = g.set_index("competencia")["beneficiarios"]
            ini, fim = s.get(a), s.get(z)
            cr.append({"contratacao_grupo": cg, "tier": tier, "inicio": a, "fim": z, "benef_inicio": ini, "benef_fim": fim,
                       "variacao_pct": round(100 * (fim / ini - 1), 1) if ini else None,
                       "crescimento_anual_pct": round(100 * ((fim / ini) ** (1 / anos) - 1), 1) if ini and anos > 0 else None,
                       "variacao_absoluta": (fim - ini) if ini is not None and fim is not None else None})
        pd.DataFrame(cr).to_csv(RESUMO / "crescimento_tiers.csv", index=False)
    sem_corr = todas[todas["tier"] == "sem correspondência"].set_index("competencia")["participacao_pct"]
    if (sem_corr > 10).any():
        log(f"AVISO: mais de 10% dos beneficiários sem plano correspondente em {list(sem_corr[sem_corr > 10].index)}")
    log(f"evolução: {len(comps)} competências de {comps[0]} a {comps[-1]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("modo", choices=["produtos", "rede", "precos", "classificar", "beneficiarios", "evolucao", "listar"])
    ap.add_argument("--semestre")
    ap.add_argument("--competencia")
    ap.add_argument("--local")
    a = ap.parse_args()
    local = Path(a.local) if a.local else None
    if a.modo == "listar":  # semestres de preço e competências de beneficiários publicados
        sem = sorted(re.findall(r"(\d{6})\.zip", " ".join(listar(URL_NTRP))))
        comp = sorted(p.strip("/") for p in listar(URL_ICB) if re.fullmatch(r"\d{6}/?", p))
        print(",".join(sem))
        print(",".join(comp))
        return
    {"produtos": lambda: modo_produtos(local), "rede": lambda: modo_rede(local),
     "precos": lambda: modo_precos(a.semestre, local), "classificar": lambda: modo_classificar(local),
     "beneficiarios": lambda: modo_beneficiarios(a.competencia, local), "evolucao": lambda: modo_evolucao(local)}[a.modo]()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sair_com_erro(e)
