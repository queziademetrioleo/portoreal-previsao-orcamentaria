import sys
import types
import unittest
from datetime import date

sys.modules.setdefault('xlrd', types.ModuleType('xlrd'))

import jinja2  # Template real também é usado pelos testes integrados de PDF.
weasyprint = types.ModuleType('weasyprint')
weasyprint.HTML = object
sys.modules.setdefault('weasyprint', weasyprint)

import previsao
import relatorio_pdf


class RelatorioPdfCalculosTest(unittest.TestCase):
    def test_grafico_usa_mesma_composicao_da_tabela_sem_provisoes(self):
        # prov_laudo/prov_incendio de sessões antigas não somam nada (José, 22/10/2026).
        linhas = [
            {'grupo': 'Conservação', 'classe': 'Manutenção Elétrica', 'final': 1200},
            {'grupo': 'Despesas Diversas', 'classe': 'Outras Despesas', 'final': 600},
            {'grupo': 'Despesas Cartoriais', 'classe': 'Cartório', 'final': 0},
            {'grupo': 'Conservação', 'classe': 'Material de Limpeza', 'final': 240},
        ]
        despesas = relatorio_pdf._consolidar_despesas_relatorio(
            linhas, {'prov_laudo': 120, 'prov_incendio': 60, 'subtotal': 2040})
        grupos = relatorio_pdf._grupos_despesas_relatorio(despesas)
        self.assertEqual([g['label'] for g in grupos], ['Gastos com conservação', 'Material de Limpeza'])
        self.assertAlmostEqual(grupos[0]['value'], 1800)
        self.assertAlmostEqual(grupos[1]['value'], 240)
        self.assertAlmostEqual(sum(g['value'] for g in grupos), 2040)

    def test_santorini_superavit_nao_gera_frase_de_insuficiencia(self):
        texto = relatorio_pdf._consideracao_suficiencia_receita(2176.58 * 12)
        self.assertIn('será suficiente', texto)
        self.assertNotIn('não será suficiente', texto)
        self.assertIn('sem utilizar o Fundo de Reserva', texto)

    def test_deficit_sem_fundo_gera_insuficiencia(self):
        self.assertIn('não será suficiente',
                      relatorio_pdf._consideracao_suficiencia_receita(-12000))

    def test_margem_pequena_cobre_despesa_com_alerta(self):
        for resultado in (0, 12000):
            texto = relatorio_pdf._consideracao_suficiencia_receita(resultado)
            self.assertNotIn('não será suficiente', texto)
            self.assertIn('requer atenção', texto)

    def test_composicao_administrativa_nunca_cita_decima_terceira_taxa(self):
        for classe in ('13º Taxa de Administração', '13o Taxa de Administracao',
                       '13. Taxa de Administração', '13ª taxa de administração',
                       'Décima terceira taxa de administração', '13° Tx. de Administração'):
            with self.subTest(classe=classe):
                linhas = [
                    {'grupo': 'Despesas Administrativas', 'classe': classe, 'final': 1200},
                    {'grupo': 'Despesas Administrativas', 'classe': 'Correios', 'final': 120},
                    {'grupo': 'Despesas Administrativas', 'classe': 'Taxa de Administração', 'final': 2400},
                ]
                self.assertEqual(relatorio_pdf._componentes_administrativas(linhas),
                                 ['Correios', 'Taxa de Administração'])
                despesas = dict(relatorio_pdf._consolidar_despesas_relatorio(linhas, {}))
                self.assertAlmostEqual(despesas['Despesas Administrativas'] * 12, 3720)

    def test_composicao_nao_repete_item_quase_igual(self):
        # José 17/11/2026: "impressão boleto condominial" e "impressão de boleto condominial" saíam os dois.
        linhas = [{'grupo': 'Despesas Administrativas', 'classe': c, 'final': 100}
                  for c in ('Xerox', 'Correio', 'Material de Expediente', 'Impressão Boleto Condominial',
                            'IMPRESSÃO DE BOLETO CONDOMINIAL', 'Xerox')]
        self.assertEqual(relatorio_pdf._componentes_administrativas(linhas),
                         ['Xerox', 'Correio', 'Material de Expediente', 'Impressão Boleto Condominial'])

    def test_composicao_apenas_com_decima_terceira_fica_sem_mencao(self):
        linhas = [{'grupo': 'Despesas Administrativas',
                   'classe': '13º Taxa de Administração', 'final': 1200}]
        self.assertEqual(relatorio_pdf._componentes_administrativas(linhas), [])

    def test_consideracoes_listam_todas_as_classes_das_categorias(self):
        linhas = [
            {'grupo': 'Conservação', 'classe': 'Manutenção Elétrica', 'final': 100},
            {'grupo': 'Conservação', 'classe': 'Manutenção Hidráulica', 'final': 200},
            {'grupo': 'Despesas Diversas', 'classe': 'Dedetização', 'final': 50},
            {'grupo': 'Conservação', 'classe': 'Item totalmente deduzido', 'final': 0},
            {'grupo': 'Despesas Diversas', 'classe': 'Seguro Predial', 'final': 80},
            {'grupo': 'Conservação', 'classe': 'Material de Limpeza', 'final': 90},
            {'grupo': 'Despesas Administrativas', 'classe': 'Xerox', 'final': 20},
            {'grupo': 'Despesas Administrativas', 'classe': 'Correios', 'final': 30},
            {'grupo': 'Despesas Administrativas', 'classe': 'Material de Expediente', 'final': 40},
        ]
        conservacao = relatorio_pdf._componentes_conservacao(
            linhas, {'prov_laudo': 120, 'prov_incendio': 60},
        )
        administrativas = relatorio_pdf._componentes_administrativas(linhas)

        self.assertEqual(conservacao, [
            'Manutenção Elétrica',
            'Manutenção Hidráulica',
            'Dedetização',
        ])
        self.assertEqual(administrativas, [
            'Xerox', 'Correios', 'Material de Expediente',
        ])

    def test_reajuste_usa_total_dividido_pela_receita_menos_um(self):
        self.assertAlmostEqual(
            relatorio_pdf._reajuste_necessario(35000, 32000),
            35000 / 32000 - 1,
        )

    def test_reajuste_usa_valor_absoluto_quando_receita_supera_total(self):
        self.assertAlmostEqual(
            relatorio_pdf._reajuste_necessario(29034.47, 32594.70),
            abs(29034.47 / 32594.70 - 1),
        )

    def test_opcoes_mostram_so_o_que_o_condominio_tem(self):
        aluguel = [{'classe': 'Aluguel de Espaço p/ Antena de Telefonia', 'mensal': 9268.95}]
        opcoes = relatorio_pdf._opcoes_receita(22631.19 * 12, 0, aluguel, 27408.72 * 12)
        self.assertEqual([o['label'] for o in opcoes], [
            'Receitas', 'Receitas + Aluguel de Espaço p/ Antena de Telefonia',
        ])
        so_receita, com_aluguel = opcoes
        self.assertAlmostEqual(so_receita['resultado'] / 12, -4777.53, places=2)
        self.assertAlmostEqual(so_receita['reajuste'], 27408.72 / 22631.19 - 1)
        self.assertAlmostEqual(com_aluguel['resultado'] / 12, 4491.42, places=2)
        self.assertEqual(com_aluguel['reajuste'], 0.0)

    def test_quatro_opcoes_quando_tem_fundo_e_aluguel(self):
        aluguel = [{'classe': 'Aluguel de Espaço', 'mensal': 1000}]
        opcoes = relatorio_pdf._opcoes_receita(24000, 6000, aluguel, 30000)
        self.assertEqual([o['label'] for o in opcoes], [
            'Receitas sem fundo de reserva', 'Receitas com fundo de reserva', 'Receitas sem fundo de reserva + Aluguel de Espaço',
            'Receitas com fundo de reserva + Aluguel de Espaço',
        ])

    def test_consideracao_com_aluguel_usa_texto_do_jose_sem_o_aluguel(self):
        aluguel = [{'classe': 'Aluguel de Espaço p/ Antena de Telefonia', 'mensal': 9268.95}]
        opcoes = relatorio_pdf._opcoes_receita(22631.19 * 12, 1000 * 12, aluguel, 27408.72 * 12)
        texto = relatorio_pdf._consideracao_opcoes(opcoes)
        self.assertIn('sugerimos um reajuste de 16,0% na taxa condominial.', texto)
        self.assertIn('recomendamos um reajuste de 21,1% na taxa condominial para os próximos 12 meses.', texto)
        self.assertNotIn('a)', texto)

    def test_consideracao_sem_fundo_so_a_frase_final(self):
        # José Henrique 29/10/2026: sem fundo de reserva, só "recomendamos um reajuste de X%".
        opcoes = relatorio_pdf._opcoes_receita(30000, 0, [], 35000)
        self.assertEqual(relatorio_pdf._consideracao_opcoes(opcoes),
                         'Recomendamos um reajuste de 16,7% na taxa condominial para os próximos 12 meses.')
        aluguel = [{'classe': 'Aluguel de Espaço', 'mensal': 100}]
        self.assertNotIn('Fundo de Reserva', relatorio_pdf._consideracao_opcoes(
            relatorio_pdf._opcoes_receita(30000, 0, aluguel, 35000)))
        self.assertEqual(relatorio_pdf._consideracao_opcoes(relatorio_pdf._opcoes_receita(36000, 0, [], 30000)),
                         'Não é necessário reajuste da taxa condominial para os próximos 12 meses.')

    def test_consideracao_sem_reajuste_nas_duas_partes(self):
        # Sem percentual mínimo (0%): texto antigo, as duas partes sem reajuste.
        texto = relatorio_pdf._consideracao_opcoes(relatorio_pdf._opcoes_receita(36000, 6000, [], 30000), 0)
        self.assertIn('prática não recomendada —, não é necessário reajuste da taxa condominial.', texto)
        self.assertIn('finalidade original, não é necessário reajuste da taxa condominial para os próximos 12 meses.',
                      texto)

    def test_sem_reajuste_nas_duas_partes_sugere_minimo_se_fundo_preservado(self):
        # José 27/11/2026 (Le Corsaire): o texto repetia "não é necessário" duas vezes.
        opcoes = relatorio_pdf._opcoes_receita(36000, 6000, [], 30000)
        self.assertEqual(
            relatorio_pdf._consideracao_opcoes(opcoes),
            'Caso os valores arrecadados para a constituição do Fundo de Reserva sejam utilizados para o '
            'custeio de despesas ordinárias — prática não recomendada —, não é necessário reajuste da taxa '
            'condominial. No entanto, caso os recursos do Fundo de Reserva sejam preservados para sua '
            'finalidade original, sugerimos um reajuste de pelo menos 5% na taxa condominial para cobrir as '
            'perdas inflacionárias do período.')
        self.assertIn('pelo menos 3,5%', relatorio_pdf._consideracao_opcoes(opcoes, 3.5))
        # com déficit no cenário preservado vale o percentual calculado, não o mínimo
        self.assertIn('recomendamos um reajuste de 16,7%', relatorio_pdf._consideracao_opcoes(
            relatorio_pdf._opcoes_receita(24000, 6000, [], 28000), 5))
        # sem fundo no relatório o mínimo não entra
        self.assertEqual(relatorio_pdf._consideracao_opcoes(relatorio_pdf._opcoes_receita(36000, 0, [], 30000), 5),
                         'Não é necessário reajuste da taxa condominial para os próximos 12 meses.')

    def test_reajuste_sem_fundo_abaixo_do_minimo_sobe_para_o_minimo(self):
        # José 29/11/2026: sem usar o fundo deu 3,1% → "recomendamos um reajuste de pelo menos 5%".
        opcoes = relatorio_pdf._opcoes_receita(97000, 6000, [], 100000)  # sem fundo 3,1%; com fundo cobre
        self.assertEqual(round(opcoes[0]['reajuste'] * 100, 1), 3.1)
        texto = relatorio_pdf._consideracao_opcoes(opcoes)
        self.assertIn('prática não recomendada —, não é necessário reajuste da taxa condominial.', texto)
        self.assertIn('finalidade original, recomendamos um reajuste de pelo menos 5% na taxa condominial '
                      'para os próximos 12 meses.', texto)
        self.assertNotIn('3,1', texto)
        # campo do modal em 0 = % calculado
        self.assertIn('recomendamos um reajuste de 3,1%', relatorio_pdf._consideracao_opcoes(opcoes, 0))
        # sem fundo no relatório: mesma regra
        self.assertEqual(relatorio_pdf._consideracao_opcoes(relatorio_pdf._opcoes_receita(97000, 0, [], 100000)),
                         'Recomendamos um reajuste de pelo menos 5% na taxa condominial para os próximos 12 meses.')
        # a partir do mínimo vale o calculado
        self.assertIn('recomendamos um reajuste de 7,5%', relatorio_pdf._consideracao_opcoes(
            relatorio_pdf._opcoes_receita(93000, 6000, [], 100000)))

    def test_percentual_minimo_vem_do_estado(self):
        estado = {'resumo': {'cenarios': {'com_fundo': {}, 'sem_fundo': {}}}}
        self.assertEqual(relatorio_pdf._reajuste_minimo_preservado(estado), 5.0)
        estado['resumo']['reajuste_fundo_preservado'] = 2.5
        self.assertEqual(relatorio_pdf._reajuste_minimo_preservado(estado), 2.5)

    def test_consideracao_com_fundo_usa_texto_do_jose(self):
        opcoes = relatorio_pdf._opcoes_receita(24000, 6000, [], 35000)
        self.assertEqual(
            relatorio_pdf._consideracao_opcoes(opcoes),
            'Caso os valores arrecadados para a constituição do Fundo de Reserva sejam utilizados para o '
            'custeio de despesas ordinárias — prática não recomendada —, sugerimos um reajuste de 16,7% na '
            'taxa condominial. No entanto, caso os recursos do Fundo de Reserva sejam preservados para sua '
            'finalidade original, recomendamos um reajuste de 45,8% na taxa condominial para os próximos 12 meses.',
        )

    def test_consideracao_com_fundo_sem_reajuste_quando_fundo_cobre(self):
        texto = relatorio_pdf._consideracao_opcoes(relatorio_pdf._opcoes_receita(24000, 6000, [], 28000))
        self.assertIn('prática não recomendada —, não é necessário reajuste da taxa condominial.', texto)
        self.assertIn('recomendamos um reajuste de 16,7%', texto)

    def test_gas_do_alma_e_do_condo21_aparece_uma_vez(self):
        self.assertEqual(relatorio_pdf._nome_na_composicao('MANUTENÇÃO DO SISTEMA DE GÁS'), 'Manutenção de Gás')
        self.assertEqual(relatorio_pdf._nome_na_composicao('Manutenção de Gás'), 'Manutenção de Gás')
        self.assertEqual(relatorio_pdf._nome_na_composicao('Consumo de Gás'), 'Consumo de Gás')

    def test_tempo_desde_reajuste_usa_meses_antes_de_um_ano(self):
        self.assertEqual(
            relatorio_pdf._tempo_desde_reajuste(2025, 10, date(2026, 8, 10)),
            '10 meses',
        )

    def test_tempo_desde_reajuste_combina_anos_e_meses(self):
        self.assertEqual(
            relatorio_pdf._tempo_desde_reajuste(2024, 6, date(2026, 8, 10)),
            '2 anos e 2 meses',
        )

    def test_despesas_do_pdf_fecham_com_subtotal_recalculado(self):
        grupo = 'Despesas Diversas'
        classe = 'Compra de Equipamentos'
        resultado = previsao.recalcular({
            'des': {'itens': [{
                'grupo': grupo,
                'classe': classe,
                'valor_pago': 300.0,
                'cat': 'Extraordinaria',
            }]},
            'bal': {
                'despesas': [{
                    'grupo': grupo,
                    'classe': classe,
                    'total': 1200.0,
                    'monthly': [100.0] * 12,
                    'n_meses': 12,
                }],
                'receitas': [],
                'total_receitas': 0,
            },
            'receita_anual': 24000.0,
            'fundo_reserva_anual': 0.0,
            'inflacao_pct': 0.10,
            'outliers_estatisticos': {},
            'pct_ia_por_classe': {},
        })
        resumo = {
            'subtotal': resultado['subtotal'],
        }
        despesas_mensais = relatorio_pdf._consolidar_despesas_relatorio(
            resultado['linhas'], resumo,
        )

        subtotal_pdf_anual = sum(valor for _, valor in despesas_mensais) * 12
        self.assertAlmostEqual(subtotal_pdf_anual, 900.0)
        self.assertAlmostEqual(subtotal_pdf_anual, resultado['subtotal'])

    def test_conservacao_omite_outros_materiais_e_renomeia_extintores(self):
        linhas = [
            {'grupo': 'Conservação', 'classe': 'Outros Materiais', 'final': 100},
            {'grupo': 'Conservação', 'classe': 'Manut. Extintores e/ou Teste mangueira', 'final': 1500},
            {'grupo': 'Conservação', 'classe': 'Manutenção Portão', 'final': 900},
        ]
        self.assertEqual(
            relatorio_pdf._componentes_conservacao(linhas, {}),
            ['Recarga de Extintores', 'Manutenção Portão'],
        )

    def test_contrato_generico_e_dividido_por_servico(self):
        linhas = [{'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'final': 12600}]
        lancamentos = []
        for mes in ('2026-06', '2026-07', '2026-08'):
            lancamentos += [
                {'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'data': f'{mes}-03',
                 'descricao': 'Segurança Eletrônica - Prevenir Segurança', 'valor_pago': 350},
                {'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'data': f'{mes}-05',
                 'descricao': 'da piscina do condomínio - Moises Antunes', 'valor_pago': 700},
            ]
        despesas = dict(relatorio_pdf._consolidar_despesas_relatorio(linhas, {}, lancamentos))
        self.assertAlmostEqual(despesas['Contrato de Segurança Eletrônica'], 350)
        self.assertAlmostEqual(despesas['Contrato de Manutenção da Piscina'], 700)
        self.assertNotIn('Contrato de Manutenção', despesas)

    def test_contrato_com_nf_sem_servico_reconhecido_nao_e_dividido(self):
        linhas = [{'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'final': 1200}]
        lancamentos = [
            {'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'data': '2026-08-03',
             'descricao': 'Segurança Eletrônica', 'valor_pago': 50},
            {'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'data': '2026-08-05',
             'descricao': 'Serviço mensal', 'valor_pago': 50},
        ]
        despesas = dict(relatorio_pdf._consolidar_despesas_relatorio(linhas, {}, lancamentos))
        self.assertAlmostEqual(despesas['Contrato de Manutenção'], 100)

    def test_berlin_classes_sem_grupo_entram_nas_categorias_sem_alterar_total(self):
        linhas = [
            {'grupo': 'Despesas com Pessoal', 'classe': 'Salário', 'final': 1200},
            *[{'grupo': '', 'classe': classe, 'final': 120} for classe in (
                'FGTS', 'FÉRIAS EMPREGADO(S)', 'ADIANTAMENTO DE SALÁRIO',
                'CONTRIBUIÇÃO SINDICAL -', 'UNIFORMES', 'VALE ALIMENTAÇÃO', 'OUTROS (PESSOAL)')],
            *[{'grupo': '', 'classe': classe, 'final': 120} for classe in (
                'OUTRAS MANUTENÇÕES', 'MATERIAL DE CÂMERAS /', 'OUTROS MATERIAIS DE',
                'LIMPEZA CAIXA DÁGUA /', 'REPARO NO ELEVADOR',
                'MANUTENÇÃO DO SISTEMA DE GÁS (Aquisição de gás GLP)')],
            {'grupo': 'Despesas Administrativas', 'classe': 'Correio', 'final': 120},
        ]
        subtotal = sum(l['final'] for l in linhas)
        despesas = relatorio_pdf._consolidar_despesas_relatorio(linhas, {'subtotal': subtotal})
        self.assertEqual([label for label, _ in despesas], [
            'Despesas com Pessoal', 'Gastos com conservação', 'Despesas Administrativas'])
        self.assertAlmostEqual(sum(v for _, v in despesas) * 12, subtotal)
        self.assertEqual(dict(despesas)['Despesas com Pessoal'], 170)
        self.assertEqual(dict(despesas)['Gastos com conservação'], 60)
        self.assertEqual(len(relatorio_pdf._componentes_conservacao(linhas, {})), 6)

    def test_contratos_com_grupo_generico_ficam_juntos_e_nomes_cortados_nao_ficam_soltos(self):
        linhas = [
            {'grupo': 'Conservação', 'classe': 'CONTRATO DE ASSINATURA DE INTERNET', 'final': 120},
            {'grupo': '', 'classe': 'CONTRATO DE ASSINATURA DE', 'final': 240},
            {'grupo': 'Despesas Administrativas', 'classe': 'CONTRATO PRESTAÇÃO SERVIÇO ADMINISTRAÇÃO', 'final': 360},
            {'grupo': '', 'classe': 'CONTRATO PRESTAÇÃO', 'final': 480},
            {'grupo': '', 'classe': 'CONTRATO DE MANUTENÇÃO DO ELEVADOR', 'final': 600},
            {'grupo': 'Contratos', 'classe': 'CONTRATO DE MANUTENÇÃO DO', 'final': 720},
            {'grupo': 'Despesas Administrativas', 'classe': 'Correio', 'final': 120},
        ]
        despesas = relatorio_pdf._consolidar_despesas_relatorio(linhas, {})
        self.assertEqual([label for label, _ in despesas], [
            'Contrato de Manutenção do Elevador', 'Contrato de Assinatura de Internet',
            'Contrato Prestação Serviço Administração', 'Despesas Administrativas'])
        self.assertAlmostEqual(sum(v for _, v in despesas) * 12, sum(l['final'] for l in linhas))
        self.assertEqual(relatorio_pdf._componentes_conservacao(linhas, {}), [])
        self.assertEqual(relatorio_pdf._componentes_administrativas(linhas), ['Correio'])

    def test_iptu_em_despesas_diversas_sai_da_conservacao_e_vira_linha_propria(self):
        # Le Corsaire (usuária 27/11/2026, vale p/ todos): IPTU lançado em Despesas Diversas.
        linhas = [
            {'grupo': 'Despesas Diversas', 'classe': 'IPTU', 'final': 8704.33},
            {'grupo': 'Despesas Diversas', 'classe': 'Manutenção de gás', 'final': 3740},
            {'grupo': 'Despesas Diversas', 'classe': 'Seguro Incêndio', 'final': 2850.9},
        ]
        despesas = relatorio_pdf._consolidar_despesas_relatorio(linhas, {})
        self.assertEqual([label for label, _ in despesas],
                         ['Gastos com conservação', 'Seguro de Incêndio Obrigatório', 'IPTU'])
        self.assertAlmostEqual(dict(despesas)['IPTU'], 8704.33 / 12)
        self.assertAlmostEqual(dict(despesas)['Gastos com conservação'], 3740 / 12)
        self.assertEqual(relatorio_pdf._componentes_conservacao(linhas, {}), ['Manutenção de Gás'])

    def test_contas_homonimas_sao_somadas_sem_descartar_pagamentos_iguais(self):
        linhas = [
            {'grupo': 'Contratos', 'classe': 'Contrato de Assinatura de Internet', 'final': 1200},
            {'grupo': 'Contratos', 'classe': 'Contrato de Assinatura de Internet', 'final': 1200},
        ]
        despesas = relatorio_pdf._consolidar_despesas_relatorio(linhas, {'subtotal': 2400})
        self.assertEqual(despesas, [('Contrato de Assinatura de Internet', 200)])

    def test_contrato_de_manutencao_geral_nao_e_somado_ao_do_elevador(self):
        # Ibiza (11/2026): elevador 465,32 + contrato geral 250 saíam como 715,32.
        linhas = [
            {'grupo': 'Contratos', 'classe': 'Contrato de Manutenção do Elevador', 'final': 5583.84},
            {'grupo': 'Contratos', 'classe': 'Contrato de Manutenção', 'final': 3000}]
        despesas = dict(relatorio_pdf._consolidar_despesas_relatorio(linhas, {}))
        self.assertAlmostEqual(despesas['Contrato de Manutenção do Elevador'], 465.32)
        self.assertAlmostEqual(despesas['Contrato de Manutenção'], 250)

    def test_prefixo_de_contrato_ambiguo_nao_escolhe_servico_arbitrariamente(self):
        linhas = [{'grupo': 'Contratos', 'classe': nome, 'final': 120} for nome in (
            'Contrato de Manutenção do Elevador', 'Contrato de Manutenção da Piscina',
            'CONTRATO DE MANUTENÇÃO')]
        despesas = dict(relatorio_pdf._consolidar_despesas_relatorio(linhas, {}))
        self.assertEqual(despesas['Contrato de manutenção'], 10)
        self.assertAlmostEqual(sum(despesas.values()), 30)


class TextoConsideracaoTest(unittest.TestCase):
    def test_frases_com_inicial_maiuscula_e_real_maiusculo(self):
        from relatorio_pdf import _texto_consideracao
        self.assertEqual(
            _texto_consideracao('A RECEITA não será suficiente. Faltam R$ 10,00 por mês.'),
            'A receita não será suficiente. Faltam R$ 10,00 por mês.')

    def test_conservacao_sem_outras_despesas_termina_com_etc(self):
        from relatorio_pdf import _nome_na_composicao
        self.assertIsNone(_nome_na_composicao('Outras Despesas'))


if __name__ == '__main__':
    unittest.main()
