"""Funções comuns às rotinas de ingestão.

Princípios:
- Nunca gravar dado tratado se o layout da fonte mudou: falhar com mensagem clara.
- Registrar no manifesto cada arquivo-fonte (URL, data, tamanho, hash, versão do script).
- Não guardar arquivo bruto no repositório (volume); só o tratado e a trilha.
"""
from __future__ import annotations

import codecs
import csv
import datetime as dt
import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable

import requests

RAIZ = Path(__file__).resolve().parents[1]
DADOS = RAIZ / "dados" / "tratados"
MANIFESTO = Path(os.environ.get("MANIFESTO_PATH", RAIZ / "manifest" / "arquivos.csv"))
ESTADO = RAIZ / "estado"
PDA = "https://dadosabertos.ans.gov.br/FTP/PDA/"
USER_AGENT = "intel-saude-dados/1.0 (pesquisa de mercado; contato no README)"

CAMPOS_MANIFESTO = [
    "processado_em", "rotina", "url", "last_modified", "bytes", "sha256",
    "linhas_lidas", "saida", "versao_script",
]


class LayoutMudou(RuntimeError):
    """A fonte mudou de formato. A rotina para sem gravar nada."""


# ---------------------------------------------------------------- utilidades

def agora() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def versao_script() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=RAIZ, stderr=subprocess.DEVNULL
        ).decode().strip()
    except Exception:
        return "sem-git"


def normalizar(texto: str) -> str:
    """Maiúsculas, sem acento, sem espaços nas pontas: para comparar nomes de colunas."""
    t = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", "_", t.strip().strip('"').upper())


def log(msg: str) -> None:
    print(f"[{agora()}] {msg}", flush=True)


# ---------------------------------------------------------------- HTTP

def sessao() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def baixar(url: str, destino: Path, tentativas: int = 4) -> dict:
    """Baixa em streaming, com novas tentativas. Devolve metadados para o manifesto."""
    ultimo_erro = None
    for n in range(1, tentativas + 1):
        try:
            with sessao().get(url, stream=True, timeout=(20, 300)) as r:
                r.raise_for_status()
                h = hashlib.sha256()
                total = 0
                with open(destino, "wb") as f:
                    for bloco in r.iter_content(1024 * 1024):
                        f.write(bloco)
                        h.update(bloco)
                        total += len(bloco)
                return {
                    "url": url,
                    "last_modified": r.headers.get("Last-Modified", ""),
                    "bytes": total,
                    "sha256": h.hexdigest(),
                }
        except Exception as e:  # rede instável em sites públicos é comum
            ultimo_erro = e
            espera = 15 * n
            log(f"falha ao baixar {url} (tentativa {n}): {e}; nova tentativa em {espera}s")
            time.sleep(espera)
    raise RuntimeError(f"não consegui baixar {url}: {ultimo_erro}")


def cabecalho(url: str) -> dict:
    r = sessao().head(url, timeout=30, allow_redirects=True)
    r.raise_for_status()
    return {"last_modified": r.headers.get("Last-Modified", ""),
            "bytes": int(r.headers.get("Content-Length", 0) or 0)}


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v and not v.startswith(("?", "/")) and v != "../":
                    self.links.append(v)


def listar(url_pasta: str) -> list[str]:
    """Lista nomes de um índice de diretório (Apache) da ANS."""
    r = sessao().get(url_pasta, timeout=60)
    r.raise_for_status()
    p = _Links()
    p.feed(r.text)
    return p.links


# ---------------------------------------------------------------- CSV dentro de ZIP

def _codificacao(z: zipfile.ZipFile, nome: str) -> str:
    """UTF-8 se o arquivo inteiro for UTF-8 válido; senão, latin-1.

    Lê em blocos com decodificador incremental: um acento cortado na borda do bloco não é erro.
    (Olhar só os primeiros 4096 bytes trocou os acentos de 18 das 66 competências de beneficiários.)
    """
    dec = codecs.getincrementaldecoder("utf-8")()
    try:
        with z.open(nome) as f:
            while bloco := f.read(8 * 1024 * 1024):
                dec.decode(bloco)
            dec.decode(b"", final=True)
    except UnicodeDecodeError:
        return "latin-1"
    return "utf-8-sig"


def codificacao_arquivo(caminho: Path) -> str:
    """Como _codificacao, para arquivo fora de ZIP: decide pelo arquivo inteiro."""
    dec = codecs.getincrementaldecoder("utf-8")()
    try:
        with open(caminho, "rb") as f:
            while bloco := f.read(8 * 1024 * 1024):
                dec.decode(bloco)
            dec.decode(b"", final=True)
    except UnicodeDecodeError:
        return "latin-1"
    return "utf-8-sig"


def abrir_csv_do_zip(caminho_zip: Path) -> tuple[io.TextIOWrapper, str, str]:
    """Abre o primeiro .csv do ZIP. Detecta codificação e separador pelo cabeçalho."""
    z = zipfile.ZipFile(caminho_zip)
    nomes = [n for n in z.namelist() if n.lower().endswith(".csv")]
    if not nomes:
        raise LayoutMudou(f"{caminho_zip.name}: nenhum .csv dentro do ZIP ({z.namelist()})")
    codificacao = _codificacao(z, nomes[0])
    with z.open(nomes[0]) as f:
        bruto = f.read(4096)
    primeira = bruto.decode(codificacao, errors="ignore").splitlines()[0]
    sep = ";" if primeira.count(";") >= primeira.count(",") else ","
    fluxo = io.TextIOWrapper(z.open(nomes[0]), encoding=codificacao, newline="")
    return fluxo, sep, nomes[0]


def mapear_colunas(colunas: Iterable[str], esperado: dict[str, list[str]], origem: str) -> dict[str, str]:
    """Liga cada campo lógico a uma coluna real, aceitando nomes alternativos.

    esperado = {"campo_logico": ["NOME_1", "NOME_ALTERNATIVO"], ...}
    Falha (LayoutMudou) se algum campo obrigatório não existir.
    """
    reais = {normalizar(c): c for c in colunas}
    mapa, faltando = {}, []
    for logico, alternativas in esperado.items():
        achou = next((reais[normalizar(a)] for a in alternativas if normalizar(a) in reais), None)
        if achou is None:
            faltando.append(f"{logico} (procurei: {', '.join(alternativas)})")
        else:
            mapa[logico] = achou
    if faltando:
        raise LayoutMudou(
            f"{origem}: colunas não encontradas -> {'; '.join(faltando)}. "
            f"Colunas presentes: {list(colunas)}"
        )
    return mapa


def numero_br(serie):
    """Converte '1.234,56' ou '1234.56' em número."""
    import pandas as pd
    s = serie.astype(str).str.strip().str.replace('"', "", regex=False)
    tem_virgula = s.str.contains(",", regex=False)
    s = s.where(~tem_virgula, s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
    return pd.to_numeric(s, errors="coerce")


# ---------------------------------------------------------------- manifesto

def registrar(rotina: str, meta: dict, linhas: int, saida: str) -> None:
    MANIFESTO.parent.mkdir(parents=True, exist_ok=True)
    novo = not MANIFESTO.exists()
    with open(MANIFESTO, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS_MANIFESTO)
        if novo:
            w.writeheader()
        w.writerow({
            "processado_em": agora(), "rotina": rotina, "url": meta.get("url", ""),
            "last_modified": meta.get("last_modified", ""), "bytes": meta.get("bytes", ""),
            "sha256": meta.get("sha256", ""), "linhas_lidas": linhas, "saida": saida,
            "versao_script": versao_script(),
        })


def ja_processado(url: str, last_modified: str, nbytes: int) -> bool:
    """True se a mesma versão do arquivo (data + tamanho) já passou pela rotina."""
    if not MANIFESTO.exists():
        return False
    with open(MANIFESTO, encoding="utf-8") as f:
        for linha in csv.DictReader(f):
            if (linha["url"] == url and linha["last_modified"] == last_modified
                    and str(linha["bytes"]) == str(nbytes)):
                return True
    return False


def pasta_temp() -> Path:
    return Path(tempfile.mkdtemp(prefix="intel-saude-"))


def sair_com_erro(e: Exception) -> None:
    log(f"ERRO: {e}")
    sys.exit(1)
