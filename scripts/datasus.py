"""Peças comuns às rotinas que leem microdados do DATASUS (R19 a R23; R17 CNES usa a reserva de espelho).

1. Download: FTP oficial (ftp.datasus.gov.br/dissemin/publicos/), com novas tentativas espaçadas. Se o FTP
   não responder, usa o espelho público mantido por Raphael Saldanha (Fiocruz), sincronizado todo dia às 3h:
   https://datasus-ftp-mirror.nyc3.cdn.digitaloceanspaces.com/<mesmo caminho do FTP sem /dissemin/publicos/>
   Motivo: o DATASUS já restringiu o FTP a acessos de fora do Brasil, e o GitHub roda nos EUA. O manifesto
   registra de onde cada arquivo veio. O espelho não lista pastas: nesse caso a rotina monta o nome esperado
   do arquivo e pergunta se ele existe. O espelho não tem CIHA.
2. Leitura: .dbc (DBF comprimido) vira .dbf com pyreaddbc.dbc2dbf; o .dbf é lido por fatias, só com os
   campos pedidos, direto dos bytes (registros de tamanho fixo). Arquivos do SIA e do SINAN têm milhões de
   linhas: ler tudo com pandas estoura a memória do GitHub.
3. Auxiliares: população do IBGE (R4) e a lista de estabelecimentos do CNES (R17), para taxas por habitante e
   para saber se o estabelecimento atende SUS.
"""
from __future__ import annotations

import ftplib
import re
import struct
import time
from pathlib import Path
from typing import Iterator

import numpy as np
import pandas as pd

from common import DADOS, ESTADO, LayoutMudou, baixar, log, pasta_temp, sessao

FTP_HOST = "ftp.datasus.gov.br"
BASE = "/dissemin/publicos/"
ESPELHO = "https://datasus-ftp-mirror.nyc3.cdn.digitaloceanspaces.com/"
UFS = ["AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI",
       "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO"]
NATUREZA = {"1": "público", "2": "privado com fins lucrativos", "3": "privado sem fins lucrativos",
            "4": "pessoa física"}


class Fonte:
    """Arquivos do DATASUS: FTP, espelho de reserva ou pasta local (testes)."""

    def __init__(self, local: str | None = None):
        self.local = Path(local) if local else None
        self.tmp = pasta_temp()
        self.origem: dict[str, str] = {}

    def listar(self, pasta: str) -> list[str]:
        """Nomes de arquivo na pasta (relativa a /dissemin/publicos/). Lista vazia se o FTP falhar."""
        if self.local:
            return sorted(p.name for p in self.local.iterdir() if p.is_file())
        for tentativa in range(3):
            try:
                with ftplib.FTP(FTP_HOST, timeout=120) as f:
                    f.login()
                    return [Path(n).name for n in f.nlst(BASE + pasta)]
            except ftplib.all_errors as e:
                log(f"FTP DATASUS: falha ao listar {pasta} ({e}); nova tentativa")
                time.sleep(20 * (tentativa + 1))
        log(f"FTP DATASUS indisponível para listar {pasta}; seguindo pelo espelho")
        return []

    def existe_no_espelho(self, pasta: str, nome: str) -> bool:
        try:
            r = sessao().head(ESPELHO + pasta + nome, timeout=30)
            return r.status_code == 200
        except Exception:
            return False

    def obter(self, pasta: str, nome: str) -> Path | None:
        """Baixa o arquivo; None se não existir em nenhuma das origens."""
        if self.local:
            achados = [p for p in self.local.iterdir() if p.stem.upper() == Path(nome).stem.upper()]
            return achados[0] if achados else None
        destino = self.tmp / nome
        for tentativa in range(3):
            try:
                with ftplib.FTP(FTP_HOST, timeout=300) as f:
                    f.login()
                    with open(destino, "wb") as out:
                        f.retrbinary(f"RETR {BASE}{pasta}{nome}", out.write)
                self.origem[nome] = f"ftp://{FTP_HOST}{BASE}{pasta}{nome}"
                return destino
            except ftplib.error_perm as e:  # 550: arquivo não existe no FTP
                log(f"FTP DATASUS: {nome} não encontrado ({e})")
                break
            except ftplib.all_errors as e:
                log(f"FTP DATASUS: falha ao baixar {nome} ({e}); nova tentativa")
                time.sleep(30 * (tentativa + 1))
        if self.existe_no_espelho(pasta, nome):
            meta = baixar(ESPELHO + pasta + nome, destino)
            self.origem[nome] = meta["url"]
            log(f"{nome}: baixado do espelho (FTP oficial indisponível)")
            return destino
        return None

    def url(self, nome: str) -> str:
        return self.origem.get(nome, f"local:{nome}")


# ------------------------------------------------------------------ leitura rápida de DBF

def _campos_dbf(f) -> tuple[int, int, int, dict[str, tuple[int, int]]]:
    cab = f.read(32)
    n, tam_cab, tam_reg = struct.unpack("<IHH", cab[4:12])
    campos, pos = {}, 1  # o 1º byte de cada registro é a marca de apagado
    while True:
        d = f.read(32)
        if not d or d[0] == 0x0D:
            break
        nome = d[:11].split(b"\x00")[0].decode("latin-1").strip().upper()
        tam = d[16]
        campos[nome] = (pos, tam)
        pos += tam
    return n, tam_cab, tam_reg, campos


def ler_campos(caminho: Path, campos: list[str], obrigatorios: list[str] | None = None,
               fatia: int = 1_000_000) -> Iterator[pd.DataFrame]:
    """Lê só os campos pedidos, por fatias, como texto sem espaços. Campos ausentes vêm vazios;
    obrigatórios ausentes param a rotina (LayoutMudou) listando os campos do arquivo."""
    campos = [c.upper() for c in campos]
    obrig = [c.upper() for c in (obrigatorios or [])]
    suf = caminho.suffix.lower()
    if suf == ".csv":  # testes e bases do OpenDataSUS
        df = pd.read_csv(caminho, dtype=str, keep_default_na=False, sep=None, engine="python", encoding="latin-1")
        df.columns = [c.upper().strip() for c in df.columns]
        faltam = [c for c in obrig if c not in df.columns]
        if faltam:
            raise LayoutMudou(f"{caminho.name}: faltam {faltam}; campos: {list(df.columns)}")
        for c in campos:
            if c not in df:
                df[c] = ""
        for i in range(0, max(len(df), 1), fatia):
            yield df[campos].iloc[i:i + fatia].apply(lambda s: s.str.strip())
        return
    if suf == ".dbc":
        import pyreaddbc
        dbf = caminho.with_suffix(".dbf")
        pyreaddbc.dbc2dbf(str(caminho), str(dbf))
        caminho = dbf
    with open(caminho, "rb") as f:
        n, tam_cab, tam_reg, disp = _campos_dbf(f)
        faltam = [c for c in obrig if c not in disp]
        if faltam:
            raise LayoutMudou(f"{caminho.name}: faltam {faltam}; campos: {list(disp)}")
        f.seek(tam_cab)
        lidos = 0
        while lidos < n:
            k = min(fatia, n - lidos)
            bruto = np.frombuffer(f.read(k * tam_reg), dtype=np.uint8)
            k = len(bruto) // tam_reg
            if k == 0:
                break
            bloco = bruto[: k * tam_reg].reshape(k, tam_reg)
            vivos = bloco[:, 0] != ord("*")
            out = {}
            for c in campos:
                if c not in disp:
                    out[c] = np.full(int(vivos.sum()), "", dtype=object)
                    continue
                ini, tam = disp[c]
                col = np.ascontiguousarray(bloco[vivos, ini:ini + tam]).view(f"S{tam}").ravel()
                out[c] = pd.Series(col).str.decode("latin-1").str.strip().to_numpy()
            lidos += k
            yield pd.DataFrame(out)


def numero(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(",", ".", regex=False), errors="coerce").fillna(0)


# ------------------------------------------------------------------ auxiliares

def populacao() -> pd.DataFrame | None:
    arq = DADOS / "ibge" / "populacao_municipio.csv.gz"
    if not arq.exists():
        return None
    p = pd.read_csv(arq, dtype={"cd_municipio_6": str, "cd_municipio": str})
    p = p[p["ano"] == p["ano"].max()]
    return p[["cd_municipio_6", "municipio", "populacao"]]


def estabelecimentos_sem_sus() -> set[str] | None:
    """Códigos CNES sem vínculo com o SUS na última competência processada pela R17 (proxy de privado puro)."""
    arq = ESTADO / "cnes_estabelecimentos_ultima.parquet"
    if not arq.exists():
        return None
    e = pd.read_parquet(arq)
    return set(e.loc[e["VINC_SUS"].astype(str) == "0", "CNES"].astype(str).str.zfill(7))


def gravar_incremental(novo: pd.DataFrame, arq: Path, chave: str) -> pd.DataFrame:
    """Substitui no arquivo as linhas cuja chave (ex.: competência, ano) aparece no novo lote."""
    arq.parent.mkdir(parents=True, exist_ok=True)
    if arq.exists():
        velho = pd.read_csv(arq, dtype=str)
        novo = pd.concat([velho[~velho[chave].isin(novo[chave].astype(str))], novo.astype(str)], ignore_index=True)
    novo.to_csv(arq, index=False)
    return novo


def mes_valido(nome: str, prefixo: str) -> str | None:
    """'RDSP2510.dbc' -> '202510' (para arquivos mensais prefixo+UF+AAMM)."""
    m = re.fullmatch(rf"{prefixo}([A-Z]{{2}})(\d{{2}})(\d{{2}})\.\w+", nome, re.I)
    return f"20{m.group(2)}{m.group(3)}" if m else None
