# tiss-cubos

Cubos agregados dos microdados TISS publicados pela ANS (Portal de Dados Abertos), para consulta rápida sem baixar dezenas de GB de arquivos brutos.

Fonte: ANS, Portal de Dados Abertos, conjunto TISS (`https://dadosabertos.ans.gov.br/FTP/PDA/TISS/`), e a nota técnica `nota_tecnica_pda_2026_conjuntos_de_dados_do_TISS.pdf`. Os dados são da ANS; este repositório só agrega.

## O que é publicado

Cada ano processado vira uma release `tiss-amb-AAAA` com quatro arquivos parquet:

| Arquivo | Grão | Medidas |
|---|---|---|
| `tiss_amb_cat_AAAA.parquet` | mês × UF × categoria × item do SIP × natureza do item × modalidade × porte | eventos, qt_paga, vl_pago, qt_informada, vl_informado, qt_paga_com_valor, vl_pago_com_valor |
| `tiss_amb_proc_AAAA.parquet` | mês × UF × categoria × procedimento × modalidade × porte | eventos, qt_paga, vl_pago, qt_informada, vl_informado, qt_paga_com_valor, vl_pago_com_valor |
| `tiss_amb_mun_AAAA.parquet` | mês × UF × município do prestador × categoria × grupo TUSS × modalidade | qt_paga, vl_pago, qt_informada, vl_informado |
| `tiss_amb_cbo_AAAA.parquet` | mês × UF × CBO × tipo de consulta × modalidade × porte | eventos, vl_total_pago, vl_total_glosa, qt_informada, vl_total_informado |

E dois resumos pequenos em `dados/tratados/tiss/`: `resumo_amb_AAAA.csv` (mês × UF × modalidade) e `categorias_amb_AAAA.csv` (UF × categoria, com a participação no valor pago).

`qt_informada` e `vl_informado` são o que o prestador cobrou (QT/VL_ITEM_EVENTO_INFORMADO). No cubo `cbo`, `qt_informada` é a soma das quantidades informadas de todos os itens do evento no DET, inclusive materiais e medicamentos (unidades diferentes misturadas).

## Anos até 2022: só valor informado

Os arquivos da ANS até 2022 não têm a quantidade nem o valor pago pela operadora: o DET não traz `QT_ITEM_EVENTO_PAGO` nem `VL_ITEM_EVENTO_PAGO`, e o CONS não traz nenhuma coluna de valor do evento. Esses anos rodam assim:

| Coluna | 2023 em diante | Até 2022 |
|---|---|---|
| `qt_paga`, `vl_pago`, `qt_paga_com_valor`, `vl_pago_com_valor` (cat, proc, mun) | preenchidas | NULL |
| `vl_total_pago`, `vl_total_glosa`, `vl_total_informado` (cbo) | preenchidas | NULL |
| `qt_informada`, `vl_informado` | preenchidas | preenchidas |

- NULL quer dizer "a fonte não informa", não zero. Não somar anos antigos com novos em `vl_pago`; para série longa, comparar `vl_informado`.
- `VL_ITEM_PAGO_FORNECEDOR`, que existe nesses anos, é o valor pago a fornecedor, outro conceito; não é o valor pago pela operadora e não é usado no lugar de `vl_pago`.
- Item sem categoria própria herda a do procedimento de maior valor **informado** do evento (nos anos com pago, o de maior valor pago).
- Nos resumos de um ano só informado, `vl_pago` fica vazio, entram `qt_informada` e `vl_informado`, a `participacao_pct` é calculada sobre `vl_informado` e a coluna `base_valor` vale `informado`. O manifesto registra cada UF-mês e o ano como "só informado".
- Preço médio pago (`vl_pago_com_valor / qt_paga_com_valor`) não existe para esses anos.

## Categorias

Cada item recebe a categoria do Mapa Assistencial da ANS (SIP): A.01 consultas ambulatoriais, A.02 consultas em pronto-socorro, B outros atendimentos ambulatoriais, C exames, D terapias, E internações, H demais despesas médico-hospitalares, I procedimentos odontológicos. A correspondência vem da tabela oficial da ANS "Compatibilização entre os procedimentos da TUSS e os itens do SIP" (Tabela DE-PARA SIP-TUSS), baixada a cada execução (`scripts/depara_sip.py`). Diária, taxa, material, medicamento e código próprio herdam a categoria do procedimento de maior valor do mesmo evento. `X` = sem classificação; `NA` = de-para indisponível na execução. Consulta registrada para CBO de fisioterapeuta, nutricionista, fonoaudiólogo, terapeuta ocupacional ou psicólogo conta em B, como no SIP.

## Cuidados (da nota técnica da ANS)

- Publicação anual; a ANS pode reprocessar arquivos ao longo do ano.
- Preço médio: usar só itens com valor pago > 0 (`vl_pago_com_valor / qt_paga_com_valor`); valor zero pode ser contrato pré-estabelecido.
- Glosa só existe por evento, não por procedimento.
- `porte` é o porte atual da operadora, não o da data do evento.
- Códigos próprios das operadoras podem não estar na TUSS. `grupo_tuss` = 3 primeiros dígitos do código da tabela 22 (aproximação).
- Cobre o que as operadoras enviam à ANS; não inclui atendimento particular nem SUS.
- O dicionário de variáveis muda entre 2022 e 2023 (ver "Anos até 2022" acima). Faixa etária também muda de texto ("50 a 59" até 2022, "50 a 59 anos" depois).

## Como rodar

Actions → `tiss` → Run workflow: modo `cubo`, ano (ex.: `2025`) e UFs (`["RS"]` para teste ou `ALL`). Cada UF roda num job; o bruto é apagado depois de agregado. Se uma UF falhar, rode de novo só ela.

Teste local: `pip install -r requirements.txt` e `python scripts/tiss.py cubo --ano 2025 --uf RS --meses 1`.
Testes com dados simulados: `python -m pytest -q tests`.
