# tiss-cubos

Cubos agregados dos microdados TISS publicados pela ANS (Portal de Dados Abertos), para consulta rápida sem baixar dezenas de GB de arquivos brutos.

Fonte: ANS, Portal de Dados Abertos, conjunto TISS (`https://dadosabertos.ans.gov.br/FTP/PDA/TISS/`), e a nota técnica `nota_tecnica_pda_2026_conjuntos_de_dados_do_TISS.pdf`. Os dados são da ANS; este repositório só agrega.

## O que é publicado

Cada ano processado vira uma release `tiss-amb-AAAA` com cinco arquivos parquet:

| Arquivo | Grão | Medidas |
|---|---|---|
| `tiss_amb_cat_AAAA.parquet` | mês × UF × categoria × item do SIP × natureza do item × modalidade × porte | eventos, qt_paga, vl_pago, qt_informada, vl_informado, qt_paga_com_valor, vl_pago_com_valor |
| `tiss_amb_proc_AAAA.parquet` | mês × UF × categoria × procedimento × modalidade × porte | eventos, qt_paga, vl_pago, qt_informada, vl_informado, qt_paga_com_valor, vl_pago_com_valor |
| `tiss_amb_mun_AAAA.parquet` | mês × UF × município do prestador × categoria × grupo TUSS × modalidade | qt_paga, vl_pago, qt_informada, vl_informado |
| `tiss_amb_cbo_AAAA.parquet` | mês × UF × CBO × tipo de consulta × modalidade × porte | eventos, vl_total_pago, vl_total_glosa, qt_informada, vl_total_informado |
| `tiss_amb_esp_AAAA.parquet` | mês × UF × especialidade do procedimento principal do atendimento × natureza do item × modalidade | eventos, qt_paga, vl_pago, qt_informada, vl_informado |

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

## Especialidades

O cubo `esp` dá a cada atendimento a especialidade do seu procedimento principal (o procedimento da TUSS 22 de maior valor pago; nos anos só informado, até 2022, o de maior valor informado, e o cubo traz `vl_pago` NULL e soma `vl_informado`), pelas regras de `config/especialidades_tuss.csv`, e leva junto todos os itens do atendimento: na quimioterapia, os antineoplásicos entram com o procedimento. Regras com `verificado = nao` (radioterapia, cirurgias de olhos e de ortopedia, por prefixo da CBHPM) precisam ser conferidas na TUSS antes de publicar. Anos já processados só ganham o cubo `esp` se o cubo do ano for rodado de novo.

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

## SIA/SUS: produção ambulatorial do SUS (rotina R19)

Fonte: DATASUS, arquivos `PA<UF><AAMM>.dbc` em `ftp://ftp.datasus.gov.br/dissemin/publicos/SIASUS/200801_/Dados/` (UFs grandes em partes a, b, c). Se o FTP oficial não responder, o script usa o espelho público sincronizado diariamente por Raphael Saldanha (Fiocruz). Os dados são do Ministério da Saúde; este repositório só agrega.

O workflow `sia` (rotina nova, sem agendamento até o escopo ser aprovado; hoje só roda à mão) foi feito para rodar todo dia 22: procura a competência mais recente com as 27 UFs e, se ela ainda não estiver publicada, processa uma UF por job e publica `sia_AAAAMM.parquet` na release `sia-AAAA`.

| Arquivo | Grão | Medidas |
|---|---|---|
| `sia_AAAAMM.parquet` | competência × município do estabelecimento × subgrupo SIGTAP (4 dígitos) × natureza do prestador × complexidade × instrumento | qtd_aprovada, valor_aprovado, qtd_com_municipio_paciente (base do percentual), qtd_paciente_de_fora |
| `dados/tratados/sia/resumo_AAAAMM.csv` | competência × UF × grupo SIGTAP × natureza | as mesmas medidas |

Cuidados: competência é o mês de processamento (some 12 meses); valor aprovado é o que o SUS paga pela tabela, não custo nem preço de mercado; "paciente de fora" só existe nos registros individualizados (BPA-I e APAC).

## RAIS: vínculos e remuneração por hora das ocupações de saúde (rotina R28)

Fonte: Ministério do Trabalho e Emprego, microdados da RAIS (vínculos), arquivos compactados em 7z publicados uma vez por ano (RAIS 2025 publicada em maio de 2026). Caminho e nomes dos arquivos são conferidos na 1ª execução: rode o workflow `rais` no modo `listar` antes de tudo.

O workflow `rais` é manual: `listar` mostra os arquivos do ano; `arquivo` processa um arquivo por job (só ocupações de saúde e estabelecimentos CNAE 86); `consolidar` junta tudo e publica na release `rais-AAAA`.

| Arquivo | Grão | Medidas |
|---|---|---|
| `rais_saude_vinculos_AAAA.parquet` (release) | um registro por vínculo de saúde, sem identificação | UF, município, CBO, CNAE, natureza, sexo, idade, horas, remuneração |
| `resumo_cbo_AAAA.csv` | Brasil e UF × ocupação (CBO) | vínculos ativos em 31/12, medianas de remuneração por hora, mensal e de horas semanais |
| `medicos_AAAA.csv` | ano | vínculos de médico e parte registrada como médico clínico |
| `estab_saude_AAAA.csv` | UF × subclasse CNAE 86 × porte | estabelecimentos e vínculos |

Cuidados: só emprego formal (médico PJ, sócio e autônomo não entram, o que subestima a renda médica); remuneração por hora = remuneração de dezembro ÷ (horas semanais contratadas × 52/12); grupos com menos de 30 vínculos são omitidos.

## Planos básicos, intermediários e premium (rotina R32)

Fonte: ANS, Portal de Dados Abertos: características dos produtos (pda-008, atualizado todo dia), valor comercial médio por município da Nota Técnica de Registro de Produto (NTRP, semestral desde 2014), hospitais da rede de cada plano (produtos e prestadores hospitalares) e beneficiários por plano (informações consolidadas, mensal desde 05/2021).

A ANS não classifica planos em básico, intermediário e premium. A regra é deste sistema e fica em `config/planos_criterios.csv`:
- **por preço** (principal): valor comercial na faixa etária de 29 a 33 anos, mediana dos municípios da UF, comparado com os planos da mesma UF, segmentação e tipo de contratação; até o percentil 40 = básico, acima do 80 = premium (grupo com menos de 10 planos fica sem classificação por preço);
- **por atributos** (sempre): quarto individual (1 ponto), abrangência nacional (1) ou estadual (0,5), sem coparticipação nem franquia (0,5), livre escolha com reembolso (1), rede hospitalar entre as 20% maiores do grupo (1); 3 pontos ou mais = premium, até 1 = básico.
- **ambulatorial** (4º tier): plano só ambulatorial (consultas, exames e terapias, sem internação), acompanhado à parte, fora da régua de preço e de pontos.
- Final = preço quando existe; senão, atributos. A concordância entre as duas leituras sai em `concordancia_preco_atributos.csv`.

O workflow `planos` (rotina nova, sem agendamento até o escopo ser aprovado; hoje só roda à mão) foi feito para rodar todo dia 10 (competência e semestre novos). 1ª carga à mão: Actions → planos → modo `carga` (junhos e dezembros desde 2021 e a última competência). Arquivos grandes na release `planos`; resumos em `dados/tratados/planos/`:

| Arquivo | Conteúdo |
|---|---|
| `evolucao_tiers_total.csv` | competência × tier: beneficiários e participação |
| `evolucao_tiers_brasil.csv` | o mesmo por tipo de contratação (individual, coletivo empresarial, coletivo por adesão) |
| `evolucao_detalhe.csv` | Brasil e UF × contratação × tier × origem da classificação (preço ou atributos) |
| `crescimento_tiers.csv` | variação e crescimento anual de cada tier entre a primeira e a última competência |
| `oferta_planos_por_ano.csv` | planos registrados por ano, segmentação, contratação, acomodação e abrangência |
| `concordancia_preco_atributos.csv`, `planos_por_tier_atributos.csv`, `dominio_*.csv` | conferência da regra e dos valores de cada campo |

Cuidados: o tier é do plano, não da pessoa; plano antigo sem preço no semestre fica com a leitura por atributos; plano anterior à Lei 9.656/1998 fica à parte; beneficiário sem plano correspondente na base de produtos aparece como "sem correspondência" (a rotina avisa se passar de 10%). Os nomes das colunas do pda-008 além das primeiras e os da NTRP e da rede não foram vistos daqui: a 1ª execução confere, e os arquivos `dominio_*.csv` mostram os valores reais de acomodação, abrangência e fator moderador para ajustar as regras.
