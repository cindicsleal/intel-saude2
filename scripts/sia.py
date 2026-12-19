"""R19 — Produção ambulatorial do SUS por município (SIA/SUS, arquivos PA do DATASUS).

O que responde: quanto o SUS compra de atendimento ambulatorial em cada praça (consultas, exames,
terapias, procedimentos), de quem compra (prestador público, privado com ou sem fins lucrativos), em que
complexidade, por quanto (valor aprovado, tabela SUS) e quanto da produção atende moradores de outras cidades.
Mostra o tamanho do "mercado SUS" para clínicas e laboratórios privados contratados.

Fonte (estrutura confirmada em 15/12/2026 por referências de terceiros; servidor não acessível daqui):
  ftp://ftp.datasus.gov.br/dissemin/publicos/SIASUS/200801_/Dados/PA<UF><AAMM>[a|b|c...].dbc
  (UFs grandes vêm em partes a, b, c). Um arquivo por UF e mês de processamento. Espelho de reserva em
  scripts/datasus.py. Campos usados: PA_UFMUN (município do estabelecimento), PA_MUNPCN (município do
  paciente, só nos registros individualizados), PA_PROC_ID (procedimento SIGTAP, 10 dígitos), PA_NAT_JUR,
  PA_NIVCPL (complexidade), PA_DOCORIG (instrumento), PA_QTDAPR, PA_VALAPR.

Cuidados que mudam o número:
  - Competência = mês de processamento; produção atrasada cai em meses seguintes: some 12 meses.
  - Valor aprovado é o que o SUS paga pela tabela, não o custo nem o preço de mercado.
  - BPA consolidado (instrumento C) não traz o município do paciente: "pacientes de fora" só vale para
    BPA individualizado e APAC. Percentual de fora = qtd_paciente_de_fora / qtd_com_municipio_paciente,
    nunca sobre qtd_aprovada.
  - Subgrupo = 4 primeiros dígitos do procedimento (grupo + subgrupo da tabela SIGTAP).

Saídas: release sia-AAAA com sia_AAAAMM.parquet (competência × município × subgrupo × natureza ×
complexidade × instrumento: qtd_aprovada, valor_aprovado, qtd_com_municipio_paciente, qtd_paciente_de_fora) e o resumo
dados/tratados/sia/resumo_AAAAMM.csv (UF × grupo × natureza).

Uso:
  python scripts/sia.py ultima                  # imprime a competência mais recente com 26+ UFs
  python scripts/sia.py cubo --comp 202509 --uf SP
  python scripts/sia.py consolidar --comp 202509
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import pandas as pd

from common import DADOS, log, registrar, sair_com_erro
from datasus import NATUREZA, Fonte, ler_campos, numero

PASTA = "SIASUS/200801_/Dados/"
SAIDA = Path("saida")
CAMPOS = ["PA_UFMUN", "PA_MUNPCN", "PA_PROC_ID", "PA_NAT_JUR", "PA_NIVCPL", "PA_DOCORIG", "PA_QTDAPR", "PA_VALAPR"]
OBRIG = ["PA_UFMUN", "PA_PROC_ID", "PA_QTDAPR", "PA_VALAPR"]
COMPLEX = {"0": "não se aplica", "1": "atenção básica", "2": "média complexidade", "3": "alta complexidade"}
INSTRUMENTO = {"C": "BPA consolidado", "I": "BPA individualizado", "P": "APAC principal", "S": "APAC secundário",
               "A": "RAAS atenção domiciliar", "B": "RAAS psicossocial"}
CHAVES = ["competencia", "cd_municipio_6", "subgrupo", "natureza", "complexidade", "instrumento"]


def arquivos_da_uf(fonte: Fonte, nomes: list[str], uf: str, comp: str) -> list[str]:
    alvo = re.compile(rf"PA{uf}{comp[2:]}[a-z]?\.(dbc|dbf|csv)", re.I)
    achados = sorted(n for n in nomes if alvo.fullmatch(n))
    if achados or fonte.local:
        return achados
    # FTP sem listagem: tenta o nome simples e as partes a, b, c... no espelho
    simples = f"PA{uf}{comp[2:]}.dbc"
    if fonte.existe_no_espelho(PASTA, simples):
        return [simples]
    partes = []
    for letra in "abcdefgh":
        nome = f"PA{uf}{comp[2:]}{letra}.dbc"
        if not fonte.existe_no_espelho(PASTA, nome):
            break
        partes.append(nome)
    return partes


def cubo(fonte: Fonte, uf: str, comp: str) -> pd.DataFrame:
    nomes = arquivos_da_uf(fonte, fonte.listar(PASTA), uf, comp)
    if not nomes:
        raise FileNotFoundError(f"SIA: nenhum arquivo PA{uf}{comp[2:]}")
    partes = []
    for nome in nomes:
        arq = fonte.obter(PASTA, nome)
        if arq is None:
            raise FileNotFoundError(nome)
        n = 0
        for df in ler_campos(arq, CAMPOS, OBRIG):
            n += len(df)
            qtd = numero(df["PA_QTDAPR"])
            mun = df["PA_UFMUN"].str[:6]
            pac = df["PA_MUNPCN"].str[:6]
            # "999999" (todo o BPA consolidado) e "000000" querem dizer não informado, não "de outra cidade"
            informado = pac.str.fullmatch(r"[1-5]\d{5}").fillna(False).astype(bool)
            fora = informado & (pac != mun)
            d = pd.DataFrame({
                "competencia": comp, "cd_municipio_6": mun,
                "subgrupo": df["PA_PROC_ID"].str.zfill(10).str[:4],
                "natureza": df["PA_NAT_JUR"].str[:1].map(NATUREZA).fillna("não informada"),
                "complexidade": df["PA_NIVCPL"].map(COMPLEX).fillna("não informada"),
                "instrumento": df["PA_DOCORIG"].map(INSTRUMENTO).fillna("outro"),
                "qtd_aprovada": qtd, "valor_aprovado": numero(df["PA_VALAPR"]),
                "qtd_com_municipio_paciente": qtd.where(informado, 0), "qtd_paciente_de_fora": qtd.where(fora, 0)})
            partes.append(d.groupby(CHAVES, as_index=False).sum())
        registrar("R19_sia", {"url": fonte.url(nome)}, n, f"sia_{comp}.parquet ({uf})")
        if not fonte.local:
            arq.unlink(missing_ok=True)
            arq.with_suffix(".dbf").unlink(missing_ok=True)
    return pd.concat(partes).groupby(CHAVES, as_index=False).sum()


def ultima(fonte: Fonte) -> str | None:
    cont: dict[str, set] = {}
    for n in fonte.listar(PASTA):
        m = re.fullmatch(r"PA([A-Z]{2})(\d{2})(\d{2})[a-z]?\.(dbc|dbf|csv)", n, re.I)
        if m:
            cont.setdefault(f"20{m.group(2)}{m.group(3)}", set()).add(m.group(1).upper())
    ok = sorted(c for c, ufs in cont.items() if len(ufs) >= 26)
    if ok:
        return ok[-1]
    hoje = pd.Timestamp.today()
    for k in range(1, 8):  # reserva pelo espelho
        aamm = (hoje - pd.DateOffset(months=k)).strftime("%y%m")
        if fonte.existe_no_espelho(PASTA, f"PASP{aamm}a.dbc") or fonte.existe_no_espelho(PASTA, f"PASP{aamm}.dbc"):
            return "20" + aamm
    return None


def consolidar(comp: str) -> None:
    partes = sorted(SAIDA.glob(f"sia_*_{comp}.parquet"))
    if not partes:
        raise FileNotFoundError(f"nenhum cubo de UF para {comp} em {SAIDA}")
    df = pd.concat(pd.read_parquet(p) for p in partes).groupby(CHAVES, as_index=False).sum()
    df.to_parquet(SAIDA / f"sia_{comp}.parquet", index=False)
    r = df.assign(uf=df["cd_municipio_6"].str[:2], grupo=df["subgrupo"].str[:2]) \
        .groupby(["competencia", "uf", "grupo", "natureza"], as_index=False)[
        ["qtd_aprovada", "valor_aprovado", "qtd_com_municipio_paciente", "qtd_paciente_de_fora"]].sum()
    pasta = DADOS / "sia"
    pasta.mkdir(parents=True, exist_ok=True)
    r.to_csv(pasta / f"resumo_{comp}.csv", index=False)
    log(f"SIA {comp}: {len(partes)} UFs, {df['qtd_aprovada'].sum():,.0f} procedimentos aprovados, "
        f"R$ {df['valor_aprovado'].sum():,.2f}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("modo", choices=["ultima", "cubo", "consolidar"])
    ap.add_argument("--comp")
    ap.add_argument("--uf")
    ap.add_argument("--local")
    a = ap.parse_args()
    fonte = Fonte(a.local)
    if a.modo == "ultima":
        c = ultima(fonte)
        if not c:
            raise RuntimeError("SIA: nenhuma competência com 26 UFs no FTP nem no espelho")
        print(c)
        return
    if a.modo == "cubo":
        SAIDA.mkdir(exist_ok=True)
        cubo(fonte, a.uf, a.comp).to_parquet(SAIDA / f"sia_{a.uf}_{a.comp}.parquet", index=False)
        return
    consolidar(a.comp)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sair_com_erro(e)
        sys.exit(1)
