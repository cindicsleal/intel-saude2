"""Layouts conferidos nos arquivos publicados em 18/12/2026 (valores sintéticos)."""
import sys
import zipfile
from pathlib import Path

import pandas as pd

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))


def test_rais_2025_virgula_e_ponto_decimal(tmp_path, monkeypatch):
    import rais
    monkeypatch.setattr(rais, "registrar", lambda *a, **k: None)
    arq = tmp_path / "RAIS_VINC_PUB_SP.COMT"
    arq.write_text('"CBO 2002 Ocupação - Código","Ind Vínculo Ativo 31/12 - Código","Qtd Hora Contr","Idade",'
                   '"Município Trab - Código","Município - Código","Natureza Jurídica - Código","Vl Rem Dezembro Nom",'
                   '"CNAE 2.0 Subclasse - Codigo","Sexo - Código","Ind Vínculo Abandonado - Código"\n'
                   '225125,1,20,40,355030,355030,2062,12000.50," 8630503",1,0\n'
                   '225125,0,20,40,355030,355030,2062,9000.00," 8630503",1,0\n', encoding="latin-1")
    d = rais.processar_vinc(arq)
    assert len(d) == 1 and d["remun_dez"].iloc[0] == 12000.5 and d["cnae"].iloc[0] == "8630503"
    assert d["uf_cod"].iloc[0] == "35" and d["sexo"].iloc[0] == "1"


def test_precos_com_codigo_da_faixa_e_sem_uf(tmp_path, monkeypatch):
    import planos
    with zipfile.ZipFile(tmp_path / "202206.zip", "w") as z:
        z.writestr("202206.csv", "CD_MUNICIPIO;ID_PLANO;CD_FAIXA_ETARIA;VCM\n355030;7;4;300,50\n355030;7;10;999,00\n")
    monkeypatch.setattr(planos, "SAIDA", tmp_path / "saida")
    planos.modo_precos("202206", tmp_path)
    p = pd.read_parquet(tmp_path / "saida/precos_202206.parquet")
    assert p[["uf", "vcm_referencia"]].values.tolist() == [["SP", 300.5]]


def test_rais_retoma_download_que_caiu(tmp_path, monkeypatch):
    import rais
    conteudo, inicios = bytes(range(250)) * 40, []

    class FTPFalso:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self): pass
        def voidcmd(self, c): pass
        def size(self, n): return len(conteudo)
        def retrbinary(self, cmd, escrever, rest=None):
            ini = rest or 0
            inicios.append(ini)
            escrever(conteudo[ini:ini + 900])
            if ini + 900 < len(conteudo):
                raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(rais.ftplib, "FTP", FTPFalso)
    monkeypatch.setattr(rais.time, "sleep", lambda s: None)
    arq = rais.obter(2025, "X.7z", None, tmp_path)
    assert arq.read_bytes() == conteudo
    assert len(inicios) == 12 and inicios[:3] == [0, 900, 1800]
