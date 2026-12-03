# Estado atual — Previsão Orçamentária

> Documento vivo. **Atualizar a cada mudança** (ver `CLAUDE.md`). Última atualização: 03/12/2026.
> Histórico detalhado de sessões antigas: `git log` e versões anteriores de `memory/`.

## O que é

Webapp interno da Porto Real Imóveis: transforma relatórios dos sistemas de
condomínio em previsão orçamentária anual (PDF para o síndico). Quem valida as
regras de negócio é o **José Henrique** (envia feedback por áudio).
IA classifica lançamentos ambíguos; aritmética é determinística; humano revisa.

## Stack e deploy

- Motor: `previsao.py` (parsers, regras, IA, receitas, inadimplência, cenários).
  Adaptadores: `parsers_alma.py`, `parsers_group.py`, `parsers_sistemas.py`, `ia_parser.py`.
- API: `webapp/backend/main.py` (FastAPI) + MySQL (`db.py`, sessões permanentes, arquivos em BLOB).
- PDF: `webapp/backend/relatorio_pdf.py` (Jinja2 + WeasyPrint; no Mac roda com `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` — pango/cairo do Homebrew;
  conferir páginas com `pdftoppm -r 50 -png`).
  XLSX: `gerador_previsao.py` (legado; não recebe as mudanças recentes do PDF).
- Frontend: React 19 + Vite + TS (`webapp/frontend/src`).
- Deploy: push no GitHub → **rebuild manual no EasyPanel** (serviço previsao). Push ≠ deploy:
  nunca dizer que está no ar sem confirmar.
- Banco prod: credenciais fora do repo (arquivo local da usuária); porta externa só aberta p/ uso pontual.
  Acesso direto do agente é bloqueado → usuária roda `! .venv/bin/python tmp/baixar_sessao.py [id]` (só leitura).\n  Desde 19/10 uploads recusados também ficam no banco (etapa/erro): pedir o protocolo mostrado na tela.
- IA: em 21/10 a usuária migrou p/ Claude via variáveis no EasyPanel (`PREVISAO_IA_PROVEDOR=anthropic`, `PREVISAO_IA_MODELO=claude-opus-5-5`,
  `ANTHROPIC_API_KEY`). ID certo é `claude-opus-5-5` (com ponto dá 404 e, sem provedor fixado, cai silenciosamente na OpenAI `gpt-6.1-sol`).
  `_anthropic_chat` não usa thinking (OpenAI usava reasoning high). Conferir `modelo_ia` da sessão nova. Defaults de `.env.example`/compose/README ainda dizem OpenAI.
- Testes: `cd webapp/backend && PYTHONPATH=../.. ../../.venv/bin/python -m unittest discover -p 'test_*.py'`
  (4 falhas conhecidas em `test_classificacao_capital` — 'projetor' voltou a CAPITAL_KW em 07/10; ver próximos passos).

## Sistemas e documentos aceitos hoje

- **Condo21 sozinho**: `balanual.xls`, `desbai06.xls`, `rec02.xls` obrigatórios; `dessin02.xls`, `inad01.xls` opcionais.
- **Group sozinho**: balancete anual, despesas detalhadas, receitas por unidade; inadimplência detalhada opcional.
- **Alma**: FIN00601 (XLSX despesas; Status opcional), Por período agrupado por contas (PDF), Contas a receber agrupado
  por conta (PDF) **ou** Rateio por Unidade (XLSX), Inadimplência **FIN00801 (XLSX, preferido)** ou PDF antigo, ou checkbox "sem inadimplência". Plano de contas Alma é interno (`data/plano_contas_alma.json`).
- **Com o Alma no conjunto, o Alma prevalece**: Condo21 envia só `desbai06`; Group só despesas detalhadas.
  Receita atual e inadimplência vêm só do Alma. Demonstrativo do sistema anterior = soma dos pagamentos
  (`parsers_alma.balance_from_payments`). Alma ocupa os meses recentes, o outro sistema os anteriores;
  no Condo21 + Alma, mês com lançamento nos dois é somado por conta (aviso na tela).

## Regras de negócio vigentes

Resumo em `regras.md`. Decisões que não podem regredir:
- Aumento previsto fixo 10%; superávit mínimo R$ 2.000/mês (R$ 24.000/ano).
- Receita ordinária = taxa condominial (com desconto embutido) + fundo de reserva + receitas recorrentes
  identificadas (ex.: aluguel de antena). **Água cobrada das unidades sempre entra** (média
  dos meses com receita no balancete; usuária 23/10/2026), assim como receitas adicionadas à mão. Fora: complemento, juros, multa, taxa extra, rendimentos, repasses.
- Seguro: última parcela da apólice vigente × total de parcelas ("Parcela N/M"), ÷12 no mensal.
- 13ª taxa de administração nunca aparece no texto público (valor continua no cálculo).
- Nome do condomínio é informado pela operação; nunca substituir pelo extraído do REC.
- Valores sempre rotulados como mensal ou anual.
- Não ajustar valores para bater artificialmente com a planilha do José.

## Gráfico de composição: barras horizontais (29/10/2026, usuária)

- A pizza virou **barras horizontais estilo editorial** (cinza #4a4a4a c/ contorno, rótulo à esquerda em até 2 linhas,
  % com vírgula na ponta, grade a cada 5%/10%, eixo até a dezena acima do maior valor). Top 5 + "Outros" por último.
- PDF: SVG `_grafico_barras_svg`; DOCX: PNG `_png_barras` com a MESMA geometria (`_layout_barras`); XLSX: gráfico
  nativo `bar` com % em fórmula (aba Dados, coluna C). Chave do contexto agora é `grafico` → `barras` (era `pizza`/`fatias`).
- No GitHub em 30/10; falta rebuild EasyPanel; XLSX não foi conferido visualmente (sem LibreOffice no Mac).

## Inadimplência Alma/Group 3 meses (17/11/2026) — no GitHub (push 17/11); falta rebuild EasyPanel

- José (Barramares XVII): 1 unidade com 2 meses de atraso não deveria contar. Usuária: "todos são 3 meses" e vale só p/ análises novas.
- `parsers_alma.MESES_INAD = 3` + `_arrears_window(base, n)` (usado por Alma PDF, FIN00801 e Group). `meses_atraso`/`meses_consecutivos` = 3.
  Ids de regra `..._2_meses_...` mantidos de propósito (chaves gravadas nas sessões). Textos de tela/PDF/main.py atualizados p/ "três meses".
- Condo21 sozinho não mudou (≥3 consecutivos). Testes atualizados + casos novos de 2 meses que não contam; suíte só com as 4 falhas de "projetor".
- Falta: rebuild EasyPanel.
- **Item 4 (17/11, José):** "impressão boleto condominial" e "impressão de boleto condominial" saíam os dois na composição das despesas administrativas.
  `relatorio_pdf._adicionar_sem_repetir` agora compara por `_chave_composicao` (sem acento/caixa/pontuação e sem "de/do/da/e/p/para"); vale p/ conservação e administrativas, PDF/DOCX/XLSX. NÃO commitado.
- **Item 7 (fundo de reserva):** tentei mudar p/ "pelo menos 5%" e depois texto fixo; a usuária mandou DESFAZER (17/11): o cálculo do % já é feito e já entra na frase,
  ficou o código original (sem `REAJUSTE_MINIMO_PRESERVADO`). Não mexer sem pedido claro; o que o José achou "confuso" (print do item 7) fica em aberto.

## Brisamar IV `328ae1883a9d` e Ibiza `29d16021d809` (15/11/2026) — seguro e elevador — commitado e no ar

- José achou seguro e elevador errados no Brisamar IV (esperado 246,53 e 547,02) e elevador errado no Ibiza (465,32, saía 715,32).
- **Seguro:** apólice nova da Tokio Marine sem "Parcela N/M" na descrição, só 2 pagos → contava 2 parcelas (986,14/ano).
  `_total_parcelas_seguro` agora herda o total da apólice anterior da mesma seguradora (`_chave_seguradora`) → 6 → 246,53/mês.
  Teste `test_seguro_apolice_nova_sem_parcela_usa_total_da_anterior`.
- **Elevador:** o cálculo da linha estava certo (547,02 e 465,32); o PDF somava o "Contrato de Manutenção" geral (415 e 250/mês) ao do elevador
  porque `_rotulo_contrato` "completava nome cortado" com o único candidato. `_CONTRATOS_GENERICOS_COMPLETOS` protege "Contrato de Manutenção".
  Teste `test_contrato_de_manutencao_geral_nao_e_somado_ao_do_elevador`. Verificado nas 2 sessões reais: 547,02 / 465,32.
- Commit `2d77ded`, push e deploy no EasyPanel FEITOS (deploy confirmado pela usuária em 17/11, rodou ~15/11). Falta reanalisar/salvar revisão do Brisamar IV (seguro); o PDF do elevador só precisa regerar.
- 4 testes de `test_classificacao_capital` ("projetor") já falhavam antes desta mudança.

## Ed. Kennedy (10/11/2026) — contrato de manutenção duplicado — commitado (`2968b3d`)

- Sessão `eea573fb0e63` (Condo21 + Alma). José: taxa deu 6.344 (ano passado 6.392 +5% → esperava ~6.712) e contrato de manutenção errado (últimos 400).
- Contrato: o Alma chama de "CONTRATO DE MANUTENÇÃO (GERAL)" o que o Condo21 chama de "Contrato de Manutenção"; eram 2 linhas (375×12 + 400×12 = 9.300).
  Alias `'contrato de manutencao (geral)'` nos 3 mapas (`parsers_alma.consolidate_balances`, `load_mixed`, `parsers_sistemas.ALIASES`) → 1 linha, 400×12 = 4.800.
  Teste: `ContratoManutencaoGeralTest` em `test_mixed_import.py`. Sessão antiga só muda ao **reanalisar**.
- Taxa: NÃO é bug. Lançado out/26 = 6.344,42; as unidades 201 (cota 288,53, metade) e 204 (285,31) têm cota abaixo do padrão
  (fundo de reserva = 10% da cota indica 577,06 e 364,81); somando 288,53 + 79,50 dá 6.712,45 (= número do José). Motivo do desconto
  desconhecido. **Pergunta aberta p/ o José:** desconsiderar esses descontos na receita? (+~R$ 4.400/ano). Regra vigente segue "taxa com desconto".

## Gráfico só com os itens do José (10/11/2026) — commitado (`9a5f0c2`)

- Pedido do José: o gráfico considera Despesas com Pessoal, Luz, Água, Tarifas Bancárias, Material de Limpeza, Gastos com
  conservação e o contrato de Terceirização de Mão de Obra. Todo o resto soma em "Outros" (última barra); % sobre o total.
  `relatorio_pdf.BARRAS_ITENS` / `_item_do_grafico` (terceirização casa por 'terceiriz'). PDF, DOCX e XLSX usam o mesmo `grafico['barras']`.
  Se nenhum item existir, cai no top 5 antigo. Teste: `GraficoItensJoseTest` em `test_relatorio_xlsx.py`.

## Último trabalho (01/12/2026) — 2 áudios José 29/11

- **Reajuste mínimo 5% sem usar o fundo:** cálculo deu 3,1% → item 7 agora "recomendamos um reajuste de pelo menos 5%".
  `relatorio_pdf.MINIMO_ABAIXO` + `_consideracao_opcoes` (PDF/DOCX) e `relatorio_xlsx._texto_opcoes` (fórmula com
  `ROUND(reaj*100,1)<X`). Campo do modal "Gerar relatório" agora aparece sempre ("Reajuste mínimo recomendado"). Regra em `regras.md`.
- **Ano da previsão** na nova análise vem com o ano seguinte (`TelaUpload.tsx`), continua editável.
- Testes em `test_relatorio_pdf_calculos.py` e `test_relatorio_xlsx.py`. No GitHub (push 03/12, junto com a mensagem do Contas a receber abaixo); **falta rebuild no EasyPanel**.

## Trabalho de 28/11/2026 — Monte Alegre (protocolo `17ec1bcc9e3b`): mensagem errada no Contas a receber

- Tela dizia "Contas a receber Almah: selecione um único mês de vencimento", mas o PDF anexado nesse campo era o
  **"Por período agrupado por contas"** (mesmo arquivo do campo do demonstrativo, hash idêntico). Erro de upload, não do motor.
- `parsers_alma.read_receivables` agora diz que o arquivo é o demonstrativo (ou que não achou "Data Vencimento") e o que anexar;
  "único mês" fica só p/ quando o período cobre mais de um mês. Teste em `test_mixed_import.py`.
- No GitHub (push 03/12); **falta rebuild**. Operação precisa reenviar com o Contas a receber (1 mês) ou o Rateio por Unidade (XLSX).

## Trabalho de 27/11/2026 — Le Corsaire Village Búzios (`390648011a91`, Condo21): abatia o complemento

- Usuária: 3 inadimplentes (AP 20, 31, 32) e o abatimento da taxa não chegava a uma taxa.
- Causa: no INAD01 o mês 11/2026 traz "Compl.Tx.Condomínio" (159,63) antes de "Tx. Condomínio" (1.553,95); o filtro
  de taxa do Condo21 aceitava o complemento ("condom" + "tx") e, empatado no mês, ficava o primeiro. Abatia 3 × 159,63.
- `previsao._eh_taxa_condominio_condo21` (exclui "compl"), usada em `main._itens_inadimplencia_tela` e na média de
  `_unidades_criticas_condo21`. Com os arquivos reais: taxa 3 × 1.553,95 = R$ 4.661,85/mês + fundo 3 × 77,72 = 233,16.
  Taxas de condomínio no relatório: 120.729,21 → ~116.546,25/mês. Testes em `test_condo21_inad_r6.py`.
- Usuária confirmou: desconto = taxa (1.553,95) + fundo; **complemento nunca, em todos os condomínios**.
  Group (Inadimplência detalhada) somava o complemento no "boleto inteiro" → `parsers_group.parse_arrears` tira as
  linhas "compl" (teste em `test_group_import.py`). Alma FIN00801 já tirava. Alma PDF antigo só traz o total do
  boleto (não dá p/ separar) — preferir FIN00801.
- **No GitHub (push 27/11); falta rebuild no EasyPanel e reanalisar o Le Corsaire** (o estado salvo guarda o abatimento antigo).

- **IPTU destacado** (usuária 27/11, todos os condomínios): `relatorio_pdf._categoria_despesa` → categoria `iptu`, linha
  "IPTU" após o seguro (PDF/Excel/Word usam a mesma tabela). Le Corsaire: conservação 7.541,61 → 6.816,24 e IPTU 725,36/mês
  (8.704,33/ano, 7 pagamentos em Despesas Diversas); subtotal igual. Teste em `test_relatorio_pdf_calculos.py`.
  Não precisa reanalisar: basta gerar o relatório de novo após o rebuild. **No GitHub (push 27/11); falta rebuild.**

- **Áudios José 27/11 (Le Corsaire):** (a) frase "Lembramos que o reajuste… fundo de reserva" volta no relatório sem
  fundo quando o condomínio cobra fundo (`fundo_cobrado` em `montar_contexto_relatorio`); (b) item 7 sem reajuste nos dois
  cenários → fundo preservado "pelo menos X%" (padrão 5%, campo no modal Gerar relatório → `reajuste_fundo_preservado`).
  PDF/DOCX/XLSX (fórmula do Excel inclui o ramo novo). Conferido nos PDFs do Le Corsaire com e sem fundo.
  (c) pró-labore "R$ 1,25 de diferença": usuária mandou IGNORAR (o PDF soma Reembolso Despesas Diversas 45,84/mês ao pró-labore).
  **No GitHub (push 27/11); falta rebuild.**

## Trabalho de 06/11/2026 — áudio José 06/11 (Cidade de Cabo Frio, pró-labore 3.242)

- José: pró-labore do síndico saiu R$ 3.242/mês; o certo é 1.621 (um salário mínimo, o ano todo).
- Causa: na junção Group + Alma o grupo vem escrito "Reembolso/Pró-labore ao Síndico" (Group) e
  "REEMBOLSO / PRÓ-LABORE AO SÍNDICO" (Alma); `norm` mantinha o espaço em volta da barra → duas linhas da
  mesma classe, e a R6 anualizava cada uma (1.621 × 12 duas vezes).
- `parsers_sistemas.group_key`: chave de grupo ignora espaço em volta de `/` e `-` (consolidação, `known` e itens
  detalhados; o item herda o grupo da linha consolidada). Com os arquivos reais: uma linha só, 1.518 ×2 + 1.621 ×10,
  R6 = R$ 19.452/ano (1.621/mês). Só o pró-labore era afetado neste condomínio. Teste em `test_sistemas.py`.
- Ainda em 2 grupos (diferença real de plano de contas, não de espaço): "Laudo de Autovistoria Predial"
  (Despesas Diversas no Group × Conservação no Alma) — não é R6, não duplica.
- **R6 por classe** (`previsao._parcelas_r6`, usada em `analisar` e `recalcular`): mesma conta anualizada em mais de uma
  linha → parcela da soma mês a mês, na linha com pagamento mais recente; as outras ficam 0 ("somada à linha …").
  Segura o dobro mesmo se o nome do grupo vier diferente de outro jeito (provado com os arquivos reais e o nome antigo).
- **Alerta na revisão** (`alertas_revisao` no estado; card "Confira antes de gerar o relatório" na aba Relatório): só
  conta R6 em 2+ grupos. Não muda número. (Alerta de "contrato sem pagamento há 3 meses" retirado: usuária não pediu.)
  Visto na simulação: **Contrato Terceirização de Mão de Obra** (Cabo Frio) pago só jun e jul/26 (12.140 cada) → R6 projeta R$ 145.680/ano.
- **Excel: gráfico de barras resiste à edição** (usuária: "se o José muda valores ou adiciona algo, o gráfico não pode
  sumir"). Reproduzido no Numbers: apagar a linha de uma conta do gráfico zerava TODAS as barras (#REF! numa linha
  contamina a SUM das porcentagens). Aba "Dados do gráfico": `IFERROR(ref*1,0)`, Outros `IFERROR(MAX(0,…),0)`,
  % `IFERROR`; gráfico `object_position 2` (move com as linhas, não encolhe). `N()` NÃO serve: o Numbers não importa e a
  aba vira valor fixo. Conferido no Numbers: valor, apagar, inserir conta e limpar valor. Excel de verdade não testado
  (não instalado). Testes em `test_relatorio_xlsx.py`. Ainda: o gráfico mostra sempre as mesmas 5 contas + Outros
  (conta nova entra em Outros; não reordena se o José mudar os valores).
- No Numbers o gráfico aparece deslocado à esquerda e corta os nomes das contas (no PDF/Excel não verificado).
- **Falta push + rebuild**; depois reanalisar a sessão do Cabo Frio (a consolidação é feita na análise).

## Trabalho de 05/11/2026 (tarde) — Cidade de Cabo Frio recusado (protocolo `d6fe1396ca95`)

- Erro "Group: soma das classes de receitas difere do total do balancete". Envio veio marcado **só Group**, com
  Rateio por Unidade (Alma) no campo de receitas Group e FIN00801 (Alma) no de inadimplência Group.
- Causa do erro: o balancete Group deste condomínio traz receitas em 1º nível ("1.2 - .Tx. Condomínio" com valores,
  sem 1.2.x) e o parser tratava todo X.Y como título de grupo. `parsers_group.parse_balance`: X.Y sem subcontas e
  com valor = conta (grupo = ela mesma). Teste em `test_group_import.py`.
- O balancete Group não tem movimento em 09–10/2026 (condomínio já no Alma). Envio certo = **Group + Alma**: Group só
  despesas detalhadas; Alma FIN00601 + demonstrativo PDF + Rateio + FIN00801. Simulado local com os arquivos reais
  (FIN/demonstrativo do envio de 04/11): passa; Group nov/25–abr/26, Alma mai–out/26; taxa R$ 49.944,09 + fundo
  R$ 4.994,29/mês (Rateio 11/2026); inadimplência R$ 1.399,71/mês (só a 410).

## Trabalho de 05/11/2026 — 2 áudios José 05/11 (Prainha `790376c4780b`, Condo21)

- **Inadimplência Condo21 abate também o fundo de reserva:** só a taxa (764,03) saía; o fundo (76,40) da unidade
  ficava na receita. `main._itens_inadimplencia_tela` (extraída de `_montar_estado`) junta o Fundo Reserva do mesmo
  mês e unidade como `partes` {taxa, fundo} — o relatório já tira cada parte da sua linha. Prainha: 3 × 840,43 →
  taxa R$ 2.292,09 + fundo R$ 229,20/mês. Alma/Group não mudam.
- **R6 = parcela vigente × 12** (José não sabia a regra e pediu uma ideia; a dele: última parcela, dividida se pagou
  atrasada junto): último pagamento ÷ meses que cobre. Prainha: Contrato 115,24 (= José); **Tx. Administração passa
  de 2.940 (média) para 3.070/mês** (reajuste de out). Vale p/ todos os condomínios (ex.: `dda8028ab309` 1.481 → 1.502).
- 05/11 19h: reanálise em prod quebrou com `NameError: inad` (a extração tirou a variável de `_montar_estado`);
  corrigido + teste que monta o estado com inadimplência.
- 05/11 noite: PDF da Prainha saiu com receita maior que a do José (taxa 42.994,04 × 42.785,68; fundo 4.375,64 ×
  4.354,80). Base igual (rec02 45.077,77 / 4.584,00); os 3 itens tinham `valor_editado` 764,03 gravado por aba aberta
  antes da reanálise (a tela manda o valor sempre) → 764,03 rateado entre taxa e fundo. Agora a tela manda `valor_base`
  e o servidor ignora valor de versão velha e não grava edição igual ao original. **Na sessão atual o 764,03 continua
  gravado**: após o rebuild, reanalisar (ou digitar 840,43) e regerar o PDF.
- Testes em `test_condo21_inad_r6.py`. No GitHub em 05/11; **falta rebuild**; depois reanalisar a Prainha (os itens
  de inadimplência são montados na análise, o recalcular do cache não refaz).

## Trabalho anterior (04/11/2026, noite) — 3 áudios José 04/11 (Cond. Ed. Prainha `790376c4780b`, Condo21)

- **Inadimplência Condo21:** a 4-201 (devia 10/2015–04/2025, paga desde 05/2025 = acordo) era abatida (R$ 693).
  `_unidades_criticas_condo21`: a sequência de 3+ meses tem de ser a atual (último mês devido ≥ mês do relatório − 2).
  Prainha: 4 → 3 unidades (4-101, 4-303, 4-304, R$ 764,03 cada). O 4º do José é escolha manual dele.
- R6 (Contrato Serasa) foi para média com mês vazio = zero (R$ 114,67) — substituída em 05/11 pela parcela vigente.
- **Taxa Extra R$ 14.312,65 (pergunta do José):** não é abatimento por valor nem por parcela; é a conta "Taxa Extra" do
  balancete (rateio "Obra de infiltração da fachada – 02/24", R$ 260/unidade no rec02) e taxa extra nunca entra na
  receita ordinária (regra fixa). Responder ao José.
- Testes em `test_condo21_inad_r6.py`. No GitHub em 04/11; **falta rebuild EasyPanel**; depois reanalisar a sessão Prainha.

## Trabalho de (04/11/2026) — áudios José 04/11 (Cidade de Cabo Frio, Group + Alma)

- **Group recusado** "condomínio não identificado em group_des.xlsx" (protocolo `e6860cc7eaf2`): o arquivo traz
  "COND CIDADE DE CABO FRIO" (sem ponto). `parsers_group.read` aceita `cond.`, `cond ` e `condominio `. Com os arquivos
  reais: Group nov/25–abr/26, Alma mai–out/26 (o Alma já repete os pagamentos Group de mai–jul; divisão automática ok).
- **Inadimplência por receita (FIN00801)**: José pediu parar de usar o PDF (soma taxa, fundo, taxa extra… num valor só e
  tira tudo da receita). Novo `parsers_alma.read_arrears_fin` (mesmo campo `alma_inad`, formato pelo conteúdo; aceita
  .xlsx/.pdf). Regra de quem entra não mudou (deve os 2 meses anteriores; mês do relatório = data de exportação do XLSX).
  Item leva `partes` {taxa, fundo, agua, gas}; `main._impacto_partes` → `resumo.impacto_receita_partes`; o relatório
  tira cada parte da sua linha, o fundo só do cenário com fundo. Cabo Frio: só a 410 (set+out) → taxa R$ 1.272,46 +
  fundo R$ 127,25 = R$ 1.399,71/mês (o PDF dava R$ 1.522,00 com taxa extra e complemento). Testes em `test_inad_fin00801.py`.
- Sessões antigas/PDF: item sem partes = tudo na taxa (igual antes).

## Trabalho de 03/11/2026 — áudio José 03/11 (Cidade de Cabo Frio, FIN Alma)

- Upload recusado com "FIN Almah: pagamento sem Data Pagto na linha 4" (protocolo `06998ea742e0`). O FIN COM coluna
  Status traz pagamento com multa/juros dividido: linha "Pago" sem data → linhas MULTA/JUROS sem Status → linha
  "TOTAL" com data e fornecedor. `read_fin` agora trata igual ao pagamento dividido do Forte Way (sem Status):
  as partes herdam data/fornecedor do TOTAL e o Status da linha principal; multa e juros entram como pagamento
  (grupo vem do demonstrativo, como qualquer conta Alma). Lançamento em aberto com partes fica fora.
  Arquivo real: 4 pagamentos assim (linhas 4, 7, 48, 194); 213 pagamentos, total R$ 421.106,87 = total do relatório.
  Teste novo em `test_mixed_import.py`. No GitHub em 03/11 (c34ea0f); **falta rebuild no EasyPanel**, depois o José reenvia.
- **Envio recusado na lista (usuária 03/11):** clicar nele dava "Erro ao carregar sessão" (sem estado → reanalisar →
  409). Agora a lista mostra o selo "Recusado — envie novamente" (`etapa` em `/api/sessoes`) e o alerta mostra o
  motivo do servidor. Envio recusado nunca é reanalisado: corrigir e enviar de novo (protocolo novo).

## Trabalho de 30/10/2026 — áudio José 29/10 (condomínio sem fundo de reserva)

- **Sem fundo no relatório, nenhuma consideração cita o fundo** (PDF/DOCX/XLSX): sai a de suficiência ("sem utilizar o
  Fundo de Reserva… suficiente") e o reajuste vira só "Recomendamos um reajuste de Y% na taxa condominial para os
  próximos 12 meses." (ou "Não é necessário reajuste…"). Vale p/ condomínio sem fundo e p/ "fundo no relatório? Não".
  Com fundo, nada muda. `idx_suficiencia` pode ser `None`. Conferido com Berlin (cópia local) nos 3 formatos.
- Quadro de leitura sem fundo: rótulo só "Receitas" (e "Receitas + Aluguel…"), usuária 30/10. Com fundo segue
  "Receitas sem/com fundo de reserva".
- No GitHub em 30/10 junto com o gráfico de barras; **falta rebuild no EasyPanel** (inclui 21–29/10).

## Trabalho de 29/10/2026 — feedback José 28/10 (vale p/ todos, PDF/DOCX/XLSX)

- **Bug seguro Alma (Chateau Canões `0973588a1d80`):** relatório saiu com Seguro de Incêndio R$ 68,89/mês
  (826,67 × 1 ÷ 12). A coluna Parcela do FIN Alma vem "01/01" (lançamento sem parcelamento), e a apólice está na
  descrição ("PARCELA 04/06", Allianz). `_total_parcelas_seguro` agora ignora coluna 1/1 → 826,67 × 6 = R$ 4.960,02/ano
  = R$ 413,34/mês. Vale p/ qualquer Alma. Após o rebuild: abrir a sessão e salvar a revisão (recalcula do cache) ou
  reanalisar; regerar o relatório. Conferir outras sessões Alma (Forte Way, Santorini, Berlin) com o mesmo padrão.
- **Conclusão sem a frase "O resultado mensal é de … (DÉFICIT/SUPERÁVIT)"**: fica só média dos N meses + inadimplência
  como redução da receita. O título colorido (superávit/déficit) continua. No XLSX a conclusão virou texto fixo.
- **Gás unificado nas considerações:** "Manutenção do Sistema de Gás" (Alma) e "Manutenção de Gás" (Condo21) saem
  como um item só, "Manutenção de Gás" (`_nome_na_composicao`). Berlin conferido. Só o texto muda; valores não.
- **Reajuste = texto do José, SEMPRE (usuária 29/10: "em ambos casos, sempre"):** "Caso os valores arrecadados para a
  constituição do Fundo de Reserva sejam utilizados… — prática não recomendada —, sugerimos um reajuste de X% … No
  entanto, caso os recursos do Fundo de Reserva sejam preservados…, recomendamos um reajuste de Y% … para os próximos
  12 meses." X = receitas com fundo, Y = sem fundo; percentuais só em número. Sem fundo (ex.: Berlin) X = Y (5,9% e
  5,9%); com aluguel o texto usa só as 2 opções sem aluguel (lista a)/b)/c) acabou); sem reajuste a parte diz "não é
  necessário reajuste da taxa condominial".
- No GitHub em 29/10 (5adfa30); **falta rebuild no EasyPanel** (inclui 21–26/10).

## Trabalho de 26/10/2026 — relatório em Excel com fórmulas, mesmo desenho do PDF

- **Gráfico de evolução mensal retirado dos 3 formatos** (usuária: "tire o gráfico de evolução mensal… de todos, não
  será mais preciso"), junto com o cálculo (`_fluxo_mensal_balanco`, `fluxo_mensal` no estado, SVG/PNG/série do Excel).
- **Sem espaços longos:** tirada a página nova forçada antes da Conclusão (PDF/DOCX/XLSX); assinatura presa ao último
  item (PDF `.fecho`, DOCX keep_with_next); espaçamentos do PDF apertados (pizza 180px, seções 14px). Santorini, Berlin
  e Aldeia saem em 2 páginas no PDF. No XLSX: pizza menor e alturas das considerações recalibradas (150 car./linha).

- **Terceiro formato: XLSX** (`relatorio_xlsx.py`, XlsxWriter; rota `POST /api/sessao/{sid}/relatorio-xlsx`; opção
  "Excel" no modal). Usuária: "tem que ser no MESMO design do DOCX e do PDF, o intuito é EXPORTAR". Uma aba, A4, mesma
  ordem/cores/logo do PDF, quebras antes da pizza e da conclusão; dados da pizza na aba "Dados do
  gráfico" (à direita da folha saíam na impressão do Numbers e encolhiam o relatório — usuária: "na hora de imprimir
  ficou estranho"). Contas são células; total, SUBTOTAL, aumento (% editável), TOTAL, quadro de leitura, pizza, conclusão e
  considerações de suficiência/opções são fórmulas. Fundo = `SUMIF(..,"*fundo de reserva*")` (SUMPRODUCT/SEARCH não
  calcula no Numbers). Cada fórmula leva o resultado em cache (prévia do Finder/WhatsApp mostrava R$ 0,00 com openpyxl).
- `montar_contexto_relatorio` agora expõe `valores` (números crus + índices das considerações dinâmicas).
- Conferido: Santorini e Berlin exportados pelo Numbers (gráficos e valores batem com o PDF). Numbers ignora a área de
  impressão/quebras; Excel de verdade ainda não foi aberto → conferir.
- **Rebuild do EasyPanel instala `xlsxwriter`** (novo no requirements).

## Trabalho de 23/10/2026 — feedback José 22/10 (Aldeia das Asas, vale p/ todos)

- **Considerações:** avisos de importação (mês não fechado, receita fixa baseada em, diferenças balancete × pagamentos)
  saíram do PDF/DOCX — documento vai ao condomínio. Ficam só na tela de análise.
- **Provisão eliminada 100% (pedido da usuária, 23/10):** não existe mais `prov_laudo`/`prov_incendio` no motor, API,
  PDF/DOCX, XLSX legado nem frontend. R4 mantém toda conta de Despesas Diversas na própria linha (menos extraordinários).
  No Aldeia vinha da "13º Taxa de Administração" lançada em Diversas (R$ 750); no Berlin, Contribuição Assistencial + 13ª
  (R$ 975,83). Sessões antigas se corrigem sozinhas: PDF/DOCX chama `recalcular` do cache, que descarta as chaves velhas.
- **Forte Way (áudio José 22/10):** Condo21 + Alma com lançamentos nos dois sistemas em 07 e 08/2026 (tarifa) não trava
  mais: `consolidate_balances` soma por conta, cobertura vira `condo21+alma` e a tela mostra aviso com o valor de cada
  sistema. Só no fluxo Condo21 + Alma; Group + Alma continua exigindo o mês de mudança.
  Testado com os arquivos reais (sessão `9e46c8126497`, recusada em 22/10): 08/2026 no Condo21 = só Tarifas Bancárias
  R$ 102,24; 07/2026 no Alma = receitas antecipadas + tarifa R$ 8,52. Depois disso apareceram mais 2 travas:
  - FIN Alma do Forte Way vem **sem coluna Status** (só pagas) e com **pagamento dividido** (partes sem data + linha
    "TOTAL" com data/fornecedor). `read_fin` agora aceita os dois; testes novos em `test_mixed_import.py`.
  - **Contas a receber exportado sem filtro de Data Vencimento** → recusa correta ("selecione um único mês").
    Resolvido com o **Rateio por Unidade (XLSX)**, aceito no MESMO campo do Contas a receber (um OU outro;
    `read_receivables` reconhece pelo conteúdo, `read_unit_apportionment` lê o XML direto porque o openpyxl recusa os
    estilos do arquivo). Forte Way: totais idênticos ao PDF (taxa 38.377,18; fundo 3.978,85; chamada de capital
    4.401,60 fica fora da receita ordinária). Análise completa local passou (receita ordinária R$ 42.356,03/mês).
- **Gráfico mensal + água na receita (decisão da usuária 23/10: "água é receita, sempre conta"):** a receita deixava
  de fora a água cobrada das unidades (Aldeia: Group 1.1.36 Água ≈ R$ 363 mil/ano vs despesa ≈ R$ 366 mil/ano), então
  a despesa ficava acima o ano todo e o déficit inflava. Agora `receitas_consumo` soma a água (média dos meses com
  receita) em `analisar`, `recalcular` e no fallback do balanço; a barra de receita do gráfico (PDF/DOCX) = total da
  tabela de receitas (taxa, fundo se marcado, água, recorrentes, **receitas manuais**, menos inadimplência); opções de
  custeio nomeiam as receitas ("Taxa de Condomínio + Água + …", não "Só Taxa"). Aldeia (cópia local, sem IA): receita
  R$ 123.417,79/mês, gráfico 6/12 meses com receita ≥ despesa (balancete real: 7/12), reajuste 61% → 20,0% / 11,8%.
  Santorini: água R$ 1.830,82/mês. Berlin e Forte Way sem receita de água (nada muda).
- **Gráfico redesenhado (usuária 23/10, vale p/ todos os condomínios):** diferença por mês, verde acima / vermelho abaixo, rótulos com ≈ (ver `regras.md`).
  PDF real do Aldeia (sessão `8b5d1beb366a`, com 5 receitas manuais do José) renderizado e conferido: 3 páginas.
- **Opções/quadro de leitura com nomes curtos:** "Receitas sem fundo de reserva" / "Receitas com fundo de reserva"
  (antes listava Taxa + Água + cada receita manual).
- **Conclusão + Considerações juntas numa página nova** (PDF e DOCX); antes a Conclusão ficava sozinha numa página.
  Considerações longas podem continuar na página seguinte, mas nenhum item é partido.
- **Lista de condomínios:** selo "Em revisão" retirado (só "Gerado" aparece).
- **Topo da aplicação:** logo branca (`public/assets/logo-branca.png`; azul virou branco, amarelo mantido) e botão
  branco "← Menu principal" no cabeçalho (upload e revisão), no lugar do "Voltar" cinza que não aparecia.
  `logo.png` (azul) continua sendo a do PDF — não trocar.
- **Aprendizado REMOVIDO (usuária 23/10: "só nos trouxe problema"):** memórias da revisão generalizavam
  entre condomínios (Nautillus XIV → Forte Way: PartnerBank, água Prolagos, gás CEG excluídos). `aprendizado.py`,
  gravação, aplicação e importação no startup saíram; tabela `aprendizado_despesas` ficou no banco, sem uso
  (nada apagado). Sessões já analisadas guardam o que ele marcou: Aldeia `8b5d1beb366a` 55 exclusões, Forte Way 6
  → decidir com o José (revisar na tela ou reanalisar, que perde as decisões já feitas na sessão).
  Scripts só leitura: `tmp/consultar_aprendizado.py <texto>`, `tmp/simular_aprendizado.py`.
- No GitHub em 23/10 (testes: só as 4 falhas conhecidas); **falta rebuild no EasyPanel** (inclui o trabalho de 21/10).

## Trabalho de 21/10/2026

- **Fundo de reserva "Não" no PDF:** o flag `com_fundo` só afetava o quadro de resultado. Agora também tira o fundo da tabela de
  receitas, das opções de custeio e da consideração do reajuste (`relatorio_pdf.py`, vale p/ todos os sistemas).
- **"Outras despesas" nunca é linha do relatório:** o resíduo sem categoria soma em "Gastos com conservação" (mantém o total;
  `test_itens_manuais` exige isso). Se o José quiser o valor FORA do total, a mudança é no motor.
- **Relatório em PDF ou Word (DOCX):** `relatorio_docx.py` (python-docx; gráficos como PNG via Pillow) consome
  `montar_contexto_relatorio` (contexto único PDF/DOCX). Rota `POST /api/sessao/{sid}/relatorio-docx`; modal escolhe o formato.
  DOCX nunca foi visto renderizado no Word (sem Word/LibreOffice no Mac) → conferir.
- **Tela de revisão:** removidos "pago/deduzido/dedução mensal equivalente" dos grupos e classes (confundiam o José).
- **Aldeia das Asas (sessão `0112033b4f75`, ano completo reexportado):** 42 lançamentos em revisão, todos da IA, ~R$ 40 mil;
  33 por descrição fraca (só nome do favorecido), resto reparo pontual vs rotina. Honorários (9 itens, ~R$ 16 mil) e a parte
  Fundo de Reserva (R$ 2.084,83) de extintores precisam de decisão do José — não confirmado se o fundo entra no total.
  Ideia pendente: regra de recorrência por favorecido / dar histórico do favorecido à IA.
- Acesso ao banco prod pelo agente funcionou em 21/10 (leitura via `tmp/baixar_sessao.py`) quando a usuária pediu explicitamente.
- Tudo no GitHub; **falta rebuild no EasyPanel** (instala `python-docx`; o XLSX usa openpyxl, já instalado).

## Trabalho de 19/10/2026

- **Bug Forte Way (Condo21 + Alma):** upload travava com "Há meses com movimentação nos dois sistemas: 10/2025 … 08/2026".
  Causa: o demonstrativo Alma exportado para o ano todo lista zerados os meses antes da migração, e
  `consolidate_balances` contava todo mês do PDF como cobertura do Alma. Agora só conta da 1ª à última movimentação
  (mesma regra do fluxo Group + Alma). Teste novo em `test_mixed_import.py`; Santorini e Berlin idênticos.
  Commit local, **falta push + rebuild**. Hipótese não confirmada com os arquivos reais: a validação roda antes de
  salvar a sessão, então os arquivos do Forte Way não ficaram no banco.

- **Bug Aldeia das Asas (Group sozinho):** "Group: conta 1.1.6 repetida no balancete". Agora linhas com o mesmo
  código na mesma seção são somadas numa conta só, com aviso na análise; a conferência com o total da seção
  continua barrando cópia indevida. Confirmado com o arquivo real (ver abaixo).

- **Upload gravado antes de validar (pedido da usuária, 19/10):** `POST /api/sessao` grava sessão + arquivos no clique
  (`etapa='recebido'`), depois valida. Recusa → `etapa='erro_validacao'` + `erro`, e a tela mostra "(Protocolo <id>)".
  Análise grava `analisado`/`erro_analise`; sessões recusadas não podem ser analisadas (409). Colunas `etapa`/`erro`
  criadas pelo `_init_schema` na subida (testado em MySQL 8.4 com esquema antigo). `tmp/baixar_sessao.py` mostra etapa e erro.
- **Aldeia das Asas conferido com os arquivos reais:** 1.1.6 Taxa Extra e 1.1.8 Compl. Tx. Condomínio vêm em 2 linhas
  cada (uma de estornos negativos) → somadas. MAS o "Despesas detalhadas" veio filtrado em **Competência 08/2026**
  (R$ 131 mil de R$ 1,49 mi do balancete); reexportar com Competência: Todas.

- **Inadimplência no Group sozinho (usuária, 19/10):** upload opcional "Inadimplência detalhada" (`group_inad`, coluna
  `arquivo_group_inad`), `parsers_group.parse_arrears` com a **regra do Alma**: mês do relatório = data de Emissão; unidade
  com boleto em aberto (sem Recebimento) nos 2 meses anteriores → abate o boleto inteiro mais recente (taxa+fundo+água,
  sem juros/multa; boleto só de acordo não conta). Confere total e nº de unidades (relatório não traz o nome do condomínio).
  Aldeia das Asas real (emissão 19/10): só Águia-201 deve 08 e 09 → abate R$ 690,50/mês.
  Corrigido junto: (a) item do Alma ("Boleto…") era descartado na montagem da tela pelo filtro "condom" — o abatimento
  Alma nunca chegava à tela/PDF (não apareceu porque Santorini/Berlin tinham 0 unidades); (b) última parcela Condo21
  escolhida comparando "MM/AAAA" como texto; (c) PDF forçava "inadimplência não apurada" para todo Group.

## Fase 2 (18/10/2026)

- Feedback José 13/10 e 17/10: seguro pela apólice vigente; considerações com maiúscula, "R$" e "etc.";
  R5 desligada (cartório em "Despesas Cartoriais e Honorários").
- **Fase 2 feita (no GitHub em 18/10; falta rebuild no EasyPanel):** com o Alma no conjunto, Condo21/Group só
  despesas detalhadas; inadimplência abate um boleto inteiro (taxa+fundo+água) da unidade que deve OS DOIS
  meses anteriores ao mês do relatório Alma (outubro → setembro e agosto); gráfico do PDF = despesa de cada mês × **receita atual** (legenda
  "Receita atual") em todos os modos.
- Prova real (`tmp/prova_codigo_novo.py`/`.txt`, dados de prod em `tmp/sessoes/`): Santorini só com
  desbai06 + Alma e Berlin só com despesas Group + Alma → subtotal, total e receita idênticos aos de antes.
  Inadimplência não exercitada com dado real (0 unidades na janela dos dois); coberta por teste unitário.

## Próximos passos

0. **Push + rebuild no EasyPanel** (27/11: complemento no lugar da taxa na inadimplência Condo21 → reanalisar Le Corsaire `390648011a91`; 06/11: pró-labore, R6 por classe, alertas, gráfico do Excel; 10/11: gráfico só com os itens do José, ainda NÃO commitado). Reanalisar o Cabo Frio, conferir pró-labore 1.621 e perguntar ao José sobre o Contrato Terceirização de Mão de Obra (só jun/jul, R6 projeta 145.680/ano). Reanalisar a Prainha e mostrar ao José a Tx. Administração 3.070 (R6 nova). José reenvia Cidade de Cabo Frio com a Group e o
   FIN00801 no campo de inadimplência. Perguntar ao José: complemento de taxa deve ser abatido também? (hoje fica fora, como na receita ordinária). Depois: gerar de novo o relatório do Chateau
   Canões (`0973588a1d80`) — o relatório recalcula do cache, não precisa reanalisar — e conferir seguro R$ 413,34/mês.
   Regra do seguro confirmada pela usuária 29/10: última parcela × nº de parcelas ÷ 12.
   Propostas em aberto (usuária ainda não decidiu): alerta na revisão quando seguro previsto ficar muito abaixo do pago
   nos últimos 12 meses; conferir seguro das outras sessões Alma no banco. Perguntar ao José: texto do reajuste em
   condomínio sem fundo (sai X = Y) e se dedetização/câmeras com dois nomes devem ser unificadas como o gás.

1. Forte Way (`9e46c8126497`): sessão preparada no banco com o Rateio; após o rebuild, abrir na lista → a aplicação
   reanalisa sozinha (IA de produção). Conferir números e `modelo_ia`.
   Reenviar Aldeia das Asas (despesas reexportadas sem filtro de competência) após o rebuild.\n   Avaliar com o José: bloquear quando as despesas detalhadas cobrem muito menos que o balancete (hoje só avisa). Se ainda acusar sobreposição, pedir os arquivos
   (o desbai06 teria pagamentos em meses que já são do Alma). Regerar PDFs (Berlin `b633bf8000b5`, Atlântico,
   Santorini) — sessões antigas mantêm o gráfico antigo até reanalisar.
2. Pedir ao José um caso real com inadimplente nos 2 últimos meses para validar o abatimento do boleto.
3. Confirmar com o José: "projetor" (refletor LED) é despesa normal? `previsao.py` CAPITAL_KW tem 'projetor' desde
   07/10 (261ec09), contrariando a correção de 05/10 (b26c1db) — são as 4 falhas de `test_classificacao_capital`.
4. Santorini: R$ 9.000 de caminhões-pipa deduzidos pela estatística precisam de validação humana.
   FIN do Alma não traz tarifas bancárias (aviso de diferença aparece; o demonstrativo Alma cobre).
5. Segurança: revisar credenciais do banco e autenticação da API (pendência registrada fora do repo).

## Arquivos locais (fora do git)

`tmp/` (backups de prod, ex.: substituição Berlin 13/10 com manifest SHA-256), `output/`, `outputs/`
(PDF/CSV de conferência Santorini). Contêm dados de clientes — nunca commitar.
