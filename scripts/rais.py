"""R28 — RAIS (Ministério do Trabalho): remuneração por hora e vínculos dos profissionais de saúde e
estabelecimentos de saúde, microdados anuais. Roda no repositório público (arquivos de vários GB).

O que responde: quanto ganha por hora contratada, com carteira ou vínculo formal, cada especialidade médica
(pela ocupação CBO de 6 dígitos) e as demais profissões de saúde, por UF e natureza do empregador; que parte
dos vínculos de médico está registrada como "médico clínico"; quantos estabelecimentos de saúde (CNAE 86)
existem por porte e município, com quantos vínculos.

Fonte (estrutura por referências de terceiros; servidor não acessível daqui):
  ftp://ftp.mtps.gov.br/pdet/microdados/RAIS/<AAAA>/  arquivos .7z de vínculos por região/UF (nomes com VINC)
  e de estabelecimentos (nomes com ESTAB). Texto com ";". Os campos são achados pelo nome normalizado (sem
  acento, minúsculas, só letras e números): cboocupacao2002, cnae20subclasse, vlremundezembronom,
  qtdhoracontr, vinculoativo3112, municipio, naturezajuridica, sexotrabalhador, idade; se faltarem, para.
  RAIS 2025 (ano-base) foi divulgada em maio de 2026.

Cálculo: remuneração por hora = remuneração de dezembro / (horas contratadas por semana × 52 / 12), só para
vínculos ativos em 31/12 com remuneração e horas positivas. Medianas, nunca médias. A RAIS cobre emprego
formal (CLT e estatutário): não cobre médico que recebe como pessoa jurídica ou autônomo (parcela relevante,
não medida aqui). O texto precisa dizer isso.

Saídas: release rais-AAAA com rais_saude_vinculos_AAAA.parquet (um registro por vínculo de saúde, sem
identificação: UF, município, CBO, CNAE, natureza, sexo, idade, horas, remuneração) e
rais_saude_estab_AAAA.parquet; resumo dados/tratados/rais/resumo_cbo_AAAA.csv (CBO × UF: vínculos, mediana
da remuneração por hora e mensal) e estab_saude_AAAA.csv (UF × subclasse CNAE 86 × porte).

Uso: python scripts/rais.py listar --ano 2025
     python scripts/rais.py arquivo --ano 2025 --nome RAIS_VINC_PUB_SP.7z
     python scripts/rais.py consolidar --ano 2025
"""
from __future__ import annotations

import argparse
import ftplib
import re
import time
import unicodedata
from pathlib import Path

import pandas as pd

from common import DADOS, RAIZ, LayoutMudou, log, pasta_temp, registrar, sair_com_erro

FTP_HOST = "ftp.mtps.gov.br"
BASE = "/pdet/microdados/RAIS/"
SAIDA = Path("saida")
OBRIG_VINC = ["cboocupacao2002", "cnae20subclasse", "vlremundezembronom", "qtdhoracontr", "vinculoativo3112",
              "municipio"]
OPC_VINC = ["naturezajuridica", "sexotrabalhador", "idade", "indvinculoabandonado"]
FAMILIAS_SAUDE = ("2251", "2252", "2253", "2231", "2232", "2234", "2235", "2236", "2237", "2238", "2515",
                  "3222", "3242", "4221")


# nomes da RAIS 2025 ("CBO 2002 Ocupação - Código") -> nomes dos anos anteriores
NOVOS = {"cbo2002ocupacao": "cboocupacao2002", "indvinculoativo3112": "vinculoativo3112",
         "vlremdezembronom": "vlremundezembronom", "sexo": "sexotrabalhador"}


def _norm(c: str) -> str:
    c = re.sub(r"\s+-\s+C[oó]digo\s*$", "", str(c), flags=re.I)
    t = unicodedata.normalize("NFKD", str(c)).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9]", "", t)
    return NOVOS.get(t, t)


def _sep(arq: Path) -> str:
    """Até 2024: ponto e vírgula, com vírgula decimal. 2025: vírgula, com ponto decimal."""
    with open(arq, encoding="latin-1") as f:
        linha = f.readline()
    return ";" if linha.count(";") >= linha.count(",") else ","


def _ftp(fn, progresso=lambda: 0):
    """Até 8 tentativas seguidas sem avançar. `progresso` diz quantos bytes já chegaram."""
    sem_avanco, antes = 0, progresso()
    while sem_avanco < 8:
        try:
            with ftplib.FTP(FTP_HOST, timeout=600, encoding="latin-1") as f:
                f.login()
                return fn(f)
        except ftplib.all_errors as e:
            agora = progresso()
            sem_avanco = 0 if agora > antes else sem_avanco + 1
            antes = agora
            log(f"FTP do MTE: falha ({e}); {agora / 1e6:.0f} MB recebidos; nova tentativa")
            time.sleep(min(30 * (sem_avanco + 1), 120))
    raise RuntimeError("FTP do MTE indisponível (ftp.mtps.gov.br)")


def listar(ano: int, local: Path | None) -> list[str]:
    if local:
        return sorted(p.name for p in local.iterdir())
    return sorted(Path(n).name for n in _ftp(lambda f: f.nlst(f"{BASE}{ano}")))


def obter(ano: int, nome: str, local: Path | None, tmp: Path) -> Path:
    if local:
        return local / nome
    destino = tmp / nome
    destino.unlink(missing_ok=True)
    tamanho = lambda: destino.stat().st_size if destino.exists() else 0

    def baixar(f):
        # o servidor derruba a conexão no meio dos arquivos grandes: retoma de onde parou
        f.voidcmd("TYPE I")
        total = f.size(f"{BASE}{ano}/{nome}")
        if tamanho() < total:
            with open(destino, "ab") as out:
                f.retrbinary(f"RETR {BASE}{ano}/{nome}", out.write, rest=tamanho() or None)
        if tamanho() != total:
            raise EOFError(f"{nome}: {tamanho()} de {total} bytes")
    _ftp(baixar, tamanho)
    return destino


def texto(arq: Path, apagar: bool) -> Path:
    if arq.suffix.lower() != ".7z":
        return arq
    import py7zr
    pasta = arq.with_suffix("")
    with py7zr.SevenZipFile(arq) as z:
        z.extractall(pasta)
    if apagar:
        arq.unlink(missing_ok=True)  # libera disco no runner
    return next(p for p in pasta.rglob("*") if p.is_file())


def leitor(arq: Path, obrig: list[str], opc: list[str]):
    sep = _sep(arq)
    cab = pd.read_csv(arq, sep=sep, nrows=0, encoding="latin-1").columns
    mapa = {c: _norm(c) for c in cab}
    faltam = [c for c in obrig if c not in mapa.values()]
    if faltam:
        raise LayoutMudou(f"{arq.name}: faltam {faltam}; campos: {sorted(mapa.values())}")
    usar = [c for c, n in mapa.items() if n in obrig + opc]
    return pd.read_csv(arq, sep=sep, usecols=usar, dtype=str, encoding="latin-1", chunksize=1_000_000), mapa


def num(s: pd.Series, ponto_decimal: bool = False) -> pd.Series:
    if ponto_decimal:  # RAIS 2025: "1835.00"; tirar o ponto multiplicaria o salário por 100
        return pd.to_numeric(s.astype(str).str.strip(), errors="coerce")
    return pd.to_numeric(s.astype(str).str.replace(".", "", regex=False).str.replace(",", ".", regex=False),
                         errors="coerce")


def processar_vinc(arq: Path) -> pd.DataFrame:
    it, mapa = leitor(arq, OBRIG_VINC, OPC_VINC)
    partes, n, ponto = [], 0, _sep(arq) == ","
    for df in it:
        df = df.rename(columns=mapa)
        n += len(df)
        cbo = df["cboocupacao2002"].astype(str).str.replace(r"\D", "", regex=True).str.zfill(6)
        cnae = df["cnae20subclasse"].astype(str).str.replace(r"\D", "", regex=True).str.zfill(7)
        ativo = df["vinculoativo3112"].astype(str).str.strip() == "1"
        if "indvinculoabandonado" in df:
            ativo &= df["indvinculoabandonado"].astype(str).str.strip() != "1"
        saude = cbo.str[:4].isin(FAMILIAS_SAUDE) | (cnae.str[:2] == "86")
        remun, horas = num(df["vlremundezembronom"], ponto), num(df["qtdhoracontr"], ponto)
        sel = ativo & saude & (remun > 0) & (horas > 0)
        d = pd.DataFrame({"uf_cod": df.loc[sel, "municipio"].astype(str).str[:2],
                          "cd_municipio_6": df.loc[sel, "municipio"].astype(str).str[:6],
                          "cbo": cbo[sel], "cnae": cnae[sel],
                          "natureza": df.loc[sel, "naturezajuridica"].astype(str).str[:1] if "naturezajuridica" in df else "",
                          "sexo": df.loc[sel, "sexotrabalhador"] if "sexotrabalhador" in df else "",
                          "idade": pd.to_numeric(df.loc[sel, "idade"], errors="coerce") if "idade" in df else pd.NA,
                          "horas_semana": horas[sel], "remun_dez": remun[sel]})
        d["remun_hora"] = (d["remun_dez"] / (d["horas_semana"] * 52 / 12)).round(2)
        partes.append(d)
    registrar("R28_rais_vinc", {"url": f"ftp://{FTP_HOST}{BASE}{arq.name}"}, n, "rais_saude_vinculos")
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()


def processar_estab(arq: Path) -> pd.DataFrame:
    it, mapa = leitor(arq, ["cnae20subclasse", "municipio"], ["qtdvinculosativos", "tamanhoestabelecimento",
                                                              "naturezajuridica"])
    partes = []
    for df in it:
        df = df.rename(columns=mapa)
        cnae = df["cnae20subclasse"].astype(str).str.replace(r"\D", "", regex=True).str.zfill(7)
        df = df[cnae.str[:2] == "86"].assign(cnae=cnae)
        d = pd.DataFrame({"uf_cod": df["municipio"].astype(str).str[:2],
                          "cd_municipio_6": df["municipio"].astype(str).str[:6], "cnae": df["cnae"],
                          "porte": df["tamanhoestabelecimento"] if "tamanhoestabelecimento" in df else "",
                          "natureza": df["naturezajuridica"].astype(str).str[:1] if "naturezajuridica" in df else "",
                          "estabelecimentos": 1,
                          "vinculos": pd.to_numeric(df.get("qtdvinculosativos", 0), errors="coerce")})
        partes.append(d.groupby(["uf_cod", "cd_municipio_6", "cnae", "porte", "natureza"], as_index=False).sum())
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()


def consolidar(ano: int) -> None:
    v = [pd.read_parquet(p) for p in SAIDA.glob("rais_vinc_*.parquet")]
    if not v:
        raise FileNotFoundError("nenhum arquivo de vínculos processado")
    vinc = pd.concat(v, ignore_index=True)
    vinc.to_parquet(SAIDA / f"rais_saude_vinculos_{ano}.parquet", index=False)
    rotulos = pd.read_csv(RAIZ / "config" / "cbo_ocupacoes.csv", dtype=str).set_index("cbo")["ocupacao"]
    linhas = []
    for nivel, g in (("Brasil", vinc.assign(recorte="BR")), ("UF", vinc.assign(recorte=vinc["uf_cod"]))):
        r = g.groupby(["recorte", "cbo"]).agg(vinculos=("remun_hora", "size"),
                                               mediana_remun_hora=("remun_hora", "median"),
                                               mediana_remun_mensal=("remun_dez", "median"),
                                               mediana_horas_semana=("horas_semana", "median")).reset_index()
        linhas.append(r.assign(nivel=nivel))
    res = pd.concat(linhas)
    res["ocupacao"] = res["cbo"].map(rotulos)
    res = res[res["vinculos"] >= 30]  # mediana com poucos vínculos não sai
    pasta = DADOS / "rais"
    pasta.mkdir(parents=True, exist_ok=True)
    res.round(2).to_csv(pasta / f"resumo_cbo_{ano}.csv", index=False)
    med = vinc[vinc["cbo"].str[:4].isin(["2251", "2252", "2253", "2231"])]
    if len(med):
        pd.DataFrame([{"ano": ano, "vinculos_medicos": len(med),
                       "pct_medico_clinico": round(100 * (med["cbo"] == "225125").mean(), 1)}]) \
            .to_csv(pasta / f"medicos_{ano}.csv", index=False)
    e = [pd.read_parquet(p) for p in SAIDA.glob("rais_estab_*.parquet")]
    if e:
        est = pd.concat(e, ignore_index=True)
        est.to_parquet(SAIDA / f"rais_saude_estab_{ano}.parquet", index=False)
        est.groupby(["uf_cod", "cnae", "porte"], as_index=False)[["estabelecimentos", "vinculos"]].sum() \
            .to_csv(pasta / f"estab_saude_{ano}.csv", index=False)
    log(f"RAIS {ano}: {len(vinc):,} vínculos de saúde")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("modo", choices=["listar", "arquivo", "consolidar"])
    ap.add_argument("--ano", type=int, required=True)
    ap.add_argument("--nome")
    ap.add_argument("--local")
    a = ap.parse_args()
    local = Path(a.local) if a.local else None
    if a.modo == "listar":
        nomes = [n for n in listar(a.ano, local) if re.search(r"(VINC|ESTAB)", n, re.I)]
        if not nomes:
            raise LayoutMudou(f"RAIS {a.ano}: nenhum arquivo VINC/ESTAB na pasta")
        print(",".join(nomes))
        return
    if a.modo == "arquivo":
        SAIDA.mkdir(exist_ok=True)
        arq = texto(obter(a.ano, a.nome, local, pasta_temp()), apagar=local is None)
        tag = re.sub(r"\W", "_", Path(a.nome).stem)
        if re.search("ESTAB", a.nome, re.I):
            processar_estab(arq).to_parquet(SAIDA / f"rais_estab_{tag}.parquet", index=False)
        else:
            processar_vinc(arq).to_parquet(SAIDA / f"rais_vinc_{tag}.parquet", index=False)
        return
    consolidar(a.ano)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sair_com_erro(e)
