"""Categorias assistenciais do Mapa Assistencial (SIP) e de-para oficial TUSS x SIP.

Para que serve: o TISS vem procedimento a procedimento (milhares de códigos TUSS). Para ler o mercado
sem se perder no detalhe, todo procedimento é agrupado nas mesmas categorias do Mapa Assistencial da
ANS, que vêm do SIP (Sistema de Informações de Produtos):

  nível 1  A.01 Consultas médicas ambulatoriais · A.02 Consultas em pronto-socorro ·
           B Outros atendimentos ambulatoriais · C Exames · D Terapias · E Internações ·
           H Demais despesas médico-hospitalares · I Procedimentos odontológicos
           (F e G existem no SIP, mas são contagens que não entram na soma de despesa)
  nível 2  item do SIP (ex.: C.07 endoscopia digestiva alta; E1.05 internação psiquiátrica)
  nível 3  procedimento TUSS (só quando a análise pede)

Fonte do agrupamento: tabela oficial da ANS "Compatibilização entre os procedimentos da TUSS e os
itens do SIP" (Tabela DE-PARA SIP-TUSS), atualizada a cada versão da TUSS 22, em
https://www.gov.br/ans/pt-br/centrais-de-conteudo/manuais-do-portal-operadoras/sip-manual-de-instalacao-historico-de-versao-e-outros-arquivos/tabela-de-para-sip-tuss
O endereço devolve o arquivo direto; formato e colunas NÃO foram verificados (o leitor web só viu
"dados binários" em 12/12/2026). Por isso a leitura detecta o formato e acha as colunas pelo conteúdo:
a de código TUSS (8 dígitos) e a de item do SIP (letra de A a I seguida de ponto ou número).
Se não achar, para com LayoutMudou.

Saídas (dados/tratados/sip/):
  depara_tuss_sip.csv     tuss, item_sip, nivel1 (todas as correspondências da tabela oficial)
  depara_resolvido.csv    tuss, categoria_amb, item_amb, categoria_hosp, item_hosp
      Um código pode cair em mais de uma categoria (ex.: cirurgia feita no consultório ou na internação).
      categoria_amb: a categoria fora de internação, pela prioridade em config/categorias_assistenciais.csv;
      categoria_hosp: E quando o código tem correspondência em internação; senão, a mesma do ambulatório.
"""
from __future__ import annotations

import io
import os
import re
import zipfile
from pathlib import Path

import pandas as pd

from common import DADOS, RAIZ, LayoutMudou, baixar, log, pasta_temp, registrar

DEPARA_URL = ("https://www.gov.br/ans/pt-br/centrais-de-conteudo/manuais-do-portal-operadoras/"
              "sip-manual-de-instalacao-historico-de-versao-e-outros-arquivos/tabela-de-para-sip-tuss")
CATEGORIAS = RAIZ / "config" / "categorias_assistenciais.csv"
PASTA = DADOS / "sip"
RE_TUSS = re.compile(r"^\d{8}$")
RE_ITEM = re.compile(r"^[A-I](\d|\.|$)")
# a tabela oficial junta categorias numa célula só: "C. EXAMES ou E. INTERNAÇÕES"
RE_OU = re.compile(r"OU(?=[A-I]\.)")
# a tabela oficial traz as consultas só como "A"; o pronto-socorro se separa pelo código TUSS
TUSS_PRONTO_SOCORRO = {"10101039"}


def categorias() -> pd.DataFrame:
    return pd.read_csv(CATEGORIAS, dtype=str, keep_default_na=False)


def nivel1(item: str) -> str:
    """Código de item do SIP -> categoria de nível 1 (A.01, A.02, B, C, D, E, F, G, H, I)."""
    t = str(item).strip().upper().replace(" ", "")
    if not t or not RE_ITEM.match(t):
        return ""
    letra = t[0]
    if letra != "A":
        return letra
    m = re.match(r"^A\.?0?([12])(\D|$)", t)
    return f"A.0{m.group(1)}" if m else "A"


# ------------------------------------------------------------------ leitura do arquivo oficial

def _tabelas(caminho: Path) -> list[pd.DataFrame]:
    """Lê todas as planilhas/CSVs do arquivo, seja xlsx, xls, ods, csv ou zip com um deles."""
    bruto = caminho.read_bytes()
    if bruto[:2] == b"PK":
        with zipfile.ZipFile(caminho) as z:
            nomes = z.namelist()
            if "[Content_Types].xml" in nomes:  # é um xlsx
                return list(pd.read_excel(caminho, sheet_name=None, dtype=str, header=None).values())
            if "mimetype" in nomes:  # ods
                return list(pd.read_excel(caminho, sheet_name=None, dtype=str, header=None, engine="odf").values())
            saida = []
            for n in nomes:
                interno = caminho.parent / Path(n).name
                if n.lower().endswith((".xlsx", ".xls", ".ods", ".csv")):
                    interno.write_bytes(z.read(n))
                    saida += _tabelas(interno)
            return saida
    if bruto[:4] == bytes.fromhex("D0CF11E0"):  # xls antigo
        return list(pd.read_excel(caminho, sheet_name=None, dtype=str, header=None).values())
    if bruto[:4] == b"%PDF":
        raise LayoutMudou("a Tabela DE-PARA SIP-TUSS veio em PDF; converter à mão ou pedir ajuste do script")
    texto = bruto.decode("utf-8-sig", errors="replace")
    sep = ";" if texto.splitlines()[0].count(";") >= texto.splitlines()[0].count(",") else ","
    return [pd.read_csv(io.StringIO(texto), sep=sep, dtype=str, header=None, keep_default_na=False)]


def extrair(tabelas: list[pd.DataFrame]) -> pd.DataFrame:
    """Acha, pelo conteúdo, a coluna de código TUSS e a coluna de item do SIP."""
    partes = []
    for t in tabelas:
        t = t.fillna("").astype(str).apply(lambda s: s.str.strip())
        if t.empty:
            continue
        tuss = t.apply(lambda s: s.str.replace(r"\D", "", regex=True).str.match(RE_TUSS).mean())
        item = t.apply(lambda s: s.str.upper().str.replace(" ", "").str.match(RE_ITEM).mean())
        if tuss.max() < 0.3 or item.max() < 0.3:
            continue
        c_tuss, c_item = tuss.idxmax(), item.idxmax()
        if c_tuss == c_item:
            continue
        df = pd.DataFrame({"tuss": t[c_tuss].str.replace(r"\D", "", regex=True),
                           "item_sip": t[c_item].str.upper().str.replace(" ", "")})
        partes.append(df[df["tuss"].str.match(RE_TUSS) & df["item_sip"].str.match(RE_ITEM)])
    if not partes:
        raise LayoutMudou("Tabela DE-PARA SIP-TUSS: não achei coluna de código TUSS (8 dígitos) "
                          "e coluna de item do SIP (A a I) na mesma planilha")
    out = pd.concat(partes)
    out["item_sip"] = out["item_sip"].str.split(RE_OU)
    out = out.explode("item_sip").drop_duplicates().reset_index(drop=True)
    out["nivel1"] = out["item_sip"].map(nivel1)
    so_letra = out["nivel1"] == "A"
    out.loc[so_letra, "nivel1"] = out.loc[so_letra, "tuss"].map(
        lambda c: "A.02" if c in TUSS_PRONTO_SOCORRO else "A.01")
    if len(out) < 1000 or out["tuss"].nunique() < 1000:
        raise LayoutMudou(f"Tabela DE-PARA SIP-TUSS com só {out['tuss'].nunique()} códigos: incompleta?")
    return out


def resolver(depara: pd.DataFrame) -> pd.DataFrame:
    """Uma categoria por código para o ambulatório e outra para a internação."""
    cat = categorias()
    entra = cat[cat["entra_no_total"] == "sim"]
    prio = {r["codigo"]: int(r["prioridade_ambulatorial"]) for _, r in entra.iterrows()
            if r["prioridade_ambulatorial"]}
    d = depara[depara["nivel1"].isin(entra["codigo"])].copy()
    d["especificidade"] = d["item_sip"].str.len()
    linhas = []
    for tuss, g in d.groupby("tuss"):
        def mais_especifico(cat_):
            h = g[g["nivel1"] == cat_].sort_values("especificidade", ascending=False)
            return h.iloc[0]["item_sip"]
        amb = sorted((c for c in g["nivel1"].unique() if c != "E"), key=lambda c: prio.get(c, 99))
        c_amb = amb[0] if amb else "E"
        c_hosp = "E" if "E" in set(g["nivel1"]) else c_amb
        linhas.append({"tuss": tuss, "categoria_amb": c_amb, "item_amb": mais_especifico(c_amb),
                       "categoria_hosp": c_hosp, "item_hosp": mais_especifico(c_hosp)})
    return pd.DataFrame(linhas)


def atualizar(local: str | None = None) -> pd.DataFrame:
    tmp = pasta_temp()
    if local:
        caminho, meta = Path(local), {"url": "local:" + Path(local).name}
    else:
        caminho = tmp / "depara_sip_tuss.bin"
        meta = baixar(DEPARA_URL, caminho)
    depara = extrair(_tabelas(caminho))
    PASTA.mkdir(parents=True, exist_ok=True)
    depara.to_csv(PASTA / "depara_tuss_sip.csv", index=False)
    res = resolver(depara)
    res.to_csv(PASTA / "depara_resolvido.csv", index=False)
    registrar("R15_depara_sip_tuss", meta, len(depara), "dados/tratados/sip/depara_resolvido.csv")
    log(f"de-para SIP-TUSS: {depara['tuss'].nunique():,} códigos TUSS; "
        + ", ".join(f"{k}={v}" for k, v in res["categoria_amb"].value_counts().items()))
    return res


def garantir() -> Path | None:
    """Devolve o de-para resolvido; tenta baixar se não existir. Sem ele, o TISS sai sem categoria."""
    arq = PASTA / "depara_resolvido.csv"
    if not arq.exists() and os.environ.get("DEPARA_SEM_DOWNLOAD"):
        log("de-para SIP-TUSS ausente e download desligado: o TISS sai com categoria 'NA'")
        return None
    if not arq.exists():
        try:
            atualizar()
        except Exception as e:  # o cubo do TISS leva horas: não derrubar por causa do de-para
            log(f"ATENÇÃO: de-para SIP-TUSS indisponível ({e}); o TISS sai com categoria 'NA'")
            return None
    return arq
