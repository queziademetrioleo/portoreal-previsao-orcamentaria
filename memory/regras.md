# Regras do motor (`previsao.py`) — como estão no código

> Fonte da verdade é o código; atualizar este resumo junto com qualquer mudança de regra.
> Última revisão: 29/10/2026.

| Regra | O que faz hoje |
|---|---|
| **R1** Obras/Benfeitorias | Grupo inteiro fora da previsão, mesmo se a revisão marcar "manter". |
| **R2** Pessoal pontual | Rescisão/indenização: deduz os lançamentos marcados como extraordinários; folha e pensão alimentícia recorrente ficam. |
| **R3** Manutenções irregulares | Outliers estatísticos (MAD) + IA marcam lançamentos extraordinários; humano confirma na revisão. |
| **R4** Despesas Diversas | Seguro tem regra própria. Todas as demais contas ficam na própria linha, menos extraordinários. **Não existe provisão** (laudo/incêndio) desde 23/10/2026 — nem nome, nem valor. |
| **R5** Cartoriais e Honorários | **Desligada em 18/10/2026.** Fica na linha própria "Despesas Cartoriais e Honorários", menos extraordinários. |
| **R6** Contratos / pró-labore / taxa de administração | **Parcela vigente × 12** (José 05/11/2026): parcela = último pagamento do balancete ÷ nº de meses que ele cobre (o próprio mês + os meses sem pagamento logo antes). Pega o reajuste mais recente (Prainha: Tx. Administração 2.875 → 3.070 em out = 3.070) e a parcela atrasada paga junto (Contrato Serasa: set 0, out 230,48 → 115,24). Meses vazios no fim (mês não fechado) ficam fora; pagamento único no ano não é dividido. A 13ª taxa não usa essa regra. **Por classe** (06/11/2026): a mesma conta em mais de uma linha (grupos escritos diferente entre sistemas) é somada mês a mês e anualizada uma vez só; conta em 2+ grupos gera alerta na revisão. |
| **Seguro** | Apólice vigente: última parcela × total de parcelas (coluna Parcela do Alma, exceto "01/01", ou "Parcela N/M" na descrição). Sem essa informação na apólice vigente, usa o total "N/M" de uma apólice anterior da mesma seguradora (mesmas 2 primeiras palavras do nome; Brisamar IV: Tokio Marine 6/6 → 493,07 × 6 ÷ 12 = 246,53). Sem apólice anterior, conta pagamentos mensais seguidos de mesmo valor (pagamento único = 1). |
| **R7** Aumento previsto | 10% fixo sobre o subtotal (não editável). |
| **R8** Inadimplência | Abate da receita (não é despesa), um mês por unidade. **Complemento de taxa nunca é abatido, em nenhum sistema/condomínio** (usuária 27/11/2026, Le Corsaire: abate a taxa 1.553,95 + fundo, não o Compl.Tx. 159,63). Só Condo21: ≥3 meses consecutivos **na sequência atual** (último mês devido = um dos 2 meses anteriores ao relatório ou o próprio mês; dívida antiga com meses recentes pagos = acordo, não entra — José 04/11/2026), abate a taxa **e o fundo de reserva** do último mês em atraso da unidade (José 05/11/2026; cada um sai da sua linha). Taxa extra, gás e complemento ficam fora. **Só Group** (Inadimplência detalhada, opcional): mesma regra do Alma — mês do relatório = data de emissão; boleto sem Recebimento nos **três** meses anteriores → abate o boleto inteiro mais recente, sem as linhas de complemento (boleto só de acordo não conta). Com Alma (e Group sozinho): unidade que deve **os três** meses anteriores ao mês do relatório Alma (outubro → setembro, agosto e julho; **3 meses desde 17/11/2026**, antes eram 2 — José, caso Barramares XVII: 1 unidade com 2 meses não é inadimplente; só vale p/ análises novas, sessões antigas não são recalculadas; débito antigo com esses meses pagos = acordo, não entra) → abate **um boleto** (o mais recente); sem registro = zero; não buscar débitos antigos do outro sistema. **Alma com FIN00801 (XLSX, preferido — José 04/11/2026):** mês do relatório = data de exportação do arquivo; cada receita sai da sua linha (taxa → Taxas de Condomínio, fundo → Fundo de Reserva, água/gás → linhas deles; sem linha → taxa); fora: multa, juros, acordo, taxa extra, complemento, fundo de obras. Fundo inadimplente só reduz o cenário/linha com fundo. PDF antigo ainda aceito: boleto inteiro sai da taxa. |
| **R9** Superávit | ≥ R$ 2.000/mês confortável; entre 0 e 2.000 insuficiente (alerta); < 0 déficit. Reajuste sugerido mira a margem mínima. |

Exceções fixas: `PONTUAL_FORA` (combate a incêndio — gasto pontual, fora); `SEMPRE_RECORRENTE`
(extintor — nunca deduzido, aparece como "Recarga de Extintores").

**Receita:** documento vigente (taxa com desconto + fundo + recorrentes identificadas) **+ água cobrada das unidades**
(média dos meses com receita no balancete, `receitas_consumo`) + receitas manuais. Fora: complemento/chamada de capital,
juros, multa, taxa extra, rendimentos, créditos.
**Sem gráfico de evolução mensal (retirado em 26/10/2026, pedido da usuária: "não será mais preciso"):** nem no
PDF, nem no DOCX, nem no XLSX; o estado da sessão também não calcula mais `fluxo_mensal`. Único gráfico: barras horizontais de composição (era pizza até 29/10/2026).
O gráfico considera só (pedido do José, 09/11/2026): Despesas com Pessoal, Luz, Água, Tarifas Bancárias, Material de Limpeza, Gastos com conservação e o contrato de Terceirização de Mão de Obra; o restante soma em "Outros" (última barra), % sobre o total das despesas.
Opções de custeio: "Receitas sem fundo de reserva" / "Receitas com fundo de reserva" (+ aluguel, se houver).
Páginas (26/10/2026, "sem espaçamentos muito longos"): sem página nova forçada — gráfico e Conclusão seguem o
fluxo (seção inteira pula de página só se não couber); assinatura presa ao último item das Considerações.

PDF (`relatorio_pdf.py`): considerações com inicial maiúscula por frase; composição de conservação
omite "Outros Materiais"/"Outras despesas" e termina com "etc."; gás do Alma e do Condo21 vira um item só
"Manutenção de Gás"; 13ª taxa de administração omitida do texto.
**IPTU tem linha própria "IPTU"** (logo após o seguro), fora de Gastos com conservação e do texto da composição,
mesmo lançado em Despesas Diversas — vale p/ todos os condomínios (usuária 27/11/2026, Le Corsaire). Só apresentação: valor e total não mudam.
Reajuste COM fundo no relatório: texto do José 28/10/2026 (aluguel fora do texto) ("Caso os valores arrecadados… prática não
recomendada —, sugerimos X%… No entanto… recomendamos Y%…"). SEM fundo no relatório (condomínio sem fundo ou "fundo no
relatório? Não"): só "Recomendamos um reajuste de Y% na taxa condominial para os próximos 12 meses." e a consideração
"sem utilizar o Fundo de Reserva… suficiente" sai (José 29/10/2026). Conclusão sem frase de resultado mensal (José 28/10/2026).
**Item 7 sem reajuste nos dois cenários** (José 27/11/2026, Le Corsaire — substitui a reversão de 17/11): uso do fundo →
"não é necessário reajuste"; fundo preservado → "sugerimos um reajuste de pelo menos X% na taxa condominial para cobrir as
perdas inflacionárias do período". X padrão 5%, editável no modal "Gerar relatório" (`resumo.reajuste_fundo_preservado`;
0 = texto antigo). Com déficit em algum cenário vale o % calculado.
**Reajuste mínimo sem usar o fundo** (José 29/11/2026): se o reajuste calculado no cenário sem fundo der entre 0 e X%
(ex.: 3,1%), o item 7 diz "recomendamos um reajuste de pelo menos X% na taxa condominial para os próximos 12 meses."
Vale com e sem fundo no relatório; mesmo campo X (padrão 5%; 0 = % calculado). A tabela "Reajuste necessário" segue
mostrando o % calculado. Sem fundo no relatório e sem déficit continua "Não é necessário reajuste".
**"Lembramos que o reajuste aplicado incidirá também sobre o Fundo de Reserva"** sai sempre que o condomínio **cobra** fundo,
mesmo com "fundo no relatório? Não"; só some quando o condomínio não cobra fundo (José 27/11/2026). É a única
citação ao fundo no relatório sem fundo.
Avisos de importação (mês não fechado, receita fixa, diferenças balancete × pagamentos) **nunca** entram nas
considerações: o documento vai ao condomínio; esses avisos ficam só na tela (José, 22/10/2026).

Sem aprendizado entre análises (retirado em 23/10/2026): cada análise usa só regras + IA; decisões valem só na sessão.

## Relatório XLSX

Gráfico de barras resiste à edição do José: aba de dados com IFERROR (conta apagada/texto = 0), sem N() (Numbers não importa), gráfico move com as linhas sem encolher.

Mesmo desenho e números do PDF, com fórmulas (linha nova com "fundo de reserva" no nome conta como fundo). Opções: sem fundo = total de receitas − Fundo − Aluguel; com fundo soma o
Fundo; "+ aluguel" soma o Aluguel. Reajuste = |TOTAL / RECEITA − 1| só com resultado negativo. Situação:
Superávit ≥ R$ 2.000/mês, Superávit insuficiente ≥ 0, senão Déficit.
