"""Importação determinística dos XLS e XLSX exportados pela Group.

Cabeçalhos identificam colunas; códigos ligam contas entre relatórios.
Valores cobrados excluídos permanecem na auditoria, nunca na projeção.
"""
import datetime as dt
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

import openpyxl
import xlrd

FILES = {'balanual': 'group_bal.xlsx', 'desbai': 'group_des.xlsx',
         'rec': 'group_rec.xlsx'}
# Opcional, como o inad01 do Condo21 (Aldeia das Asas, 10/2026).
ARREARS_FILE = 'group_inad.xlsx'
MONTHS = {name: i for i, name in enumerate(
    ('jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'), 1)}


def norm(value):
    text = unicodedata.normalize('NFD', str(value or '').strip().lower())
    return ' '.join(''.join(c for c in text if unicodedata.category(c) != 'Mn').split())


def money(value):
    if value is None or str(value).strip() in ('', '-', '–'):
        return Decimal(0)
    text = str(value).strip().replace('R$', '').strip()
    if ',' in text:
        text = text.replace('.', '').replace(',', '.')
    try:
        result = Decimal(text)
        if not result.is_finite():
            raise InvalidOperation
        return result.quantize(Decimal('0.01'))
    except InvalidOperation as exc:
        raise ValueError(f'Group: valor monetário inválido: {value!r}.') from exc


def account(value):
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)+)\s*-\s*(.+?)\s*', str(value or ''))
    return (match[1], match[2].lstrip('.').strip()) if match else (None, None)


def date(value):
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.datetime.strptime(str(value).strip(), '%d/%m/%Y').date()
    except ValueError as exc:
        raise ValueError(f'Group: data inválida: {value!r}.') from exc


def month(value):
    if isinstance(value, (dt.date, dt.datetime)):
        return value.strftime('%m/%Y')
    text = norm(value)
    numeric = re.fullmatch(r'(\d{2})/(\d{4})', text)
    named = re.fullmatch(r'([a-z]{3})\.?/(\d{4})', text)
    if numeric:
        m, year = int(numeric[1]), int(numeric[2])
    elif named and named[1] in MONTHS:
        m, year = MONTHS[named[1]], int(named[2])
    else:
        return None
    try:
        return dt.date(year, m, 1).strftime('%m/%Y')
    except ValueError:
        return None


def read(path):
    rows = read_rows(path)
    # "Cond. Ed. X", "Condomínio X" ou "COND X" (Cidade de Cabo Frio, 11/2026).
    names = [str(row[0]).strip() for row in rows if row and
             re.match(r'(cond\.|cond |condominio )', norm(row[0]))]
    if not names:
        raise ValueError(f'Group: condomínio não identificado em {Path(path).name}.')
    return rows, names[0]


def read_rows(path):
    try:
        with open(path, 'rb') as source:
            signature = source.read(8)
        if signature == bytes.fromhex('d0cf11e0a1b11ae1'):
            wb = xlrd.open_workbook(path)
            sheet = wb.sheet_by_index(0)
            rows = [tuple(xlrd.xldate_as_datetime(cell.value, wb.datemode)
                          if cell.ctype == xlrd.XL_CELL_DATE else cell.value
                          for cell in sheet.row(index)) for index in range(sheet.nrows)]
        else:
            with open(path, 'rb') as source:
                wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
                try:
                    rows = [tuple(row) for row in wb.worksheets[0].iter_rows(values_only=True)]
                finally:
                    wb.close()
    except Exception as exc:
        raise ValueError(f'Group: não foi possível ler {Path(path).name} como XLS ou XLSX.') from exc
    return rows


def header(rows, required):
    for i, row in enumerate(rows):
        cols = {norm(v): c for c, v in enumerate(row) if v is not None}
        if all(label in cols for label in required):
            return i, cols
    raise ValueError('Group: cabeçalho não encontrado: ' + ', '.join(required) + '.')


def parse_balance(path):
    rows, name = read(path)
    start, cols = header(rows, ('classe de conta', 'total'))
    month_cols = [(i, month(v)) for i, v in enumerate(rows[start]) if month(v)]
    labels = [label for _, label in month_cols]
    if len(labels) != 12 or len(set(labels)) != 12:
        raise ValueError('Group: o balancete anual deve conter 12 meses distintos.')
    indices = [int(label[3:]) * 12 + int(label[:2]) for label in labels]
    if any(b - a != 1 for a, b in zip(indices, indices[1:])):
        raise ValueError('Group: os meses do balancete devem ser consecutivos e estar em ordem.')
    sections = {'receitas': [], 'despesas': []}
    totals = {}
    section = group = group_code = None
    seen = set()
    warnings = []
    # Conta de 1º nível sem subcontas é a própria conta (Cidade de Cabo Frio, 11/2026:
    # "1.2 - Tx. Condomínio" com valores, sem 1.2.x); com subcontas é título de grupo.
    codes = {account(row[cols['classe de conta']])[0] for row in rows[start + 1:]}
    parents = {c.rsplit('.', 1)[0] for c in codes if c and c.count('.') > 1}
    for row_no, row in enumerate(rows[start + 1:], start + 2):
        label = row[cols['classe de conta']]
        normalized = norm(label)
        if normalized in sections:
            section, group, group_code = normalized, None, None
            continue
        if normalized in ('total de receitas', 'total de despesas'):
            kind = normalized.removeprefix('total de ')
            totals[kind] = money(row[cols['total']])
            section = None
            continue
        if not section:
            continue
        code, title = account(label)
        if not code:
            continue
        if code.count('.') == 1:
            group_code, group = code, title
            if code in parents or row[cols['total']] in (None, ''):
                continue
        elif not group_code or not code.startswith(group_code + '.'):
            raise ValueError(f'Group: conta {code} sem grupo correspondente na linha {row_no}.')
        values = [money(row[c]) for c, _ in month_cols]
        total = money(row[cols['total']])
        if abs(sum(values) - total) > Decimal('0.01'):
            raise ValueError(f'Group: soma mensal da conta {code} difere do total informado.')
        if code in seen:
            # O Group pode listar a mesma conta em mais de uma linha (Aldeia das Asas,
            # 1.1.6 Taxa Extra, 10/2026). Somar mantém o cruzamento por código com as
            # despesas detalhadas; a conferência com o total da seção barra cópia indevida.
            previous = next((r for r in sections[section] if r['codigo'] == code), None)
            if not previous:
                raise ValueError(f'Group: conta {code} repetida em receitas e despesas do balancete.')
            previous['monthly'] = [round(a + float(b), 2) for a, b in zip(previous['monthly'], values)]
            previous['total'] = round(previous['total'] + float(total), 2)
            previous['media'] = previous['total'] / 12
            previous['n_meses'] = sum(abs(v) > 0.005 for v in previous['monthly'])
            warnings.append(f'Group: conta {code} aparece em mais de uma linha do balancete '
                            f'("{previous["classe"]}" e "{title}"); os valores foram somados.')
            continue
        seen.add(code)
        sections[section].append({'grupo': group, 'classe': title, 'codigo': code,
                                  'codigo_grupo': group_code, 'monthly': list(map(float, values)),
                                  'total': float(total), 'media': float(total / 12),
                                  'n_meses': sum(v != 0 for v in values), 'linha_origem': row_no})
    for kind, accounts in sections.items():
        if not accounts or kind not in totals:
            raise ValueError(f'Group: seção de {kind} incompleta no balancete.')
        if abs(sum(money(r['total']) for r in accounts) - totals[kind]) > Decimal('0.01'):
            raise ValueError(f'Group: soma das classes de {kind} difere do total do balancete.')
    if any('mes nao fechado' in norm(v) for r in rows for v in r if v):
        warnings.append('Group: o balancete contém pelo menos um mês não fechado; confira a cobertura antes de gerar a previsão.')
    empty = [label for i, label in enumerate(labels) if not any(
        abs(r['monthly'][i]) > 0.005 for section_rows in sections.values() for r in section_rows)]
    if empty:
        warnings.append('Group: meses sem movimentação: ' + ', '.join(empty) +
                        '. O relatório não comprova se são meses completos ou ausência de dados.')
    previous = [r for r in rows if norm(r[0]) == 'saldo anterior']
    final = [r for r in rows if norm(r[0]) == 'saldo total']
    return {**sections, 'total_receitas': float(totals['receitas']),
            'total_despesas': float(totals['despesas']), 'meses': labels, 'n_meses': 12,
            'saldo_inicial': float(money(previous[0][month_cols[0][0]])) if previous else None,
            'saldo_final': float(money(final[-1][month_cols[-1][0]])) if final else None,
            'nome_condominio': name, 'avisos': warnings}


def parse_expenses(path):
    rows, name = read(path)
    start, cols = header(rows, ('classe de conta', 'fornecedor', 'competencia',
                               'vencimento', 'pagamento', 'valor lancado (r$)', 'valor pago (r$)', 'descricao'))
    items, class_totals, group_totals = [], defaultdict(Decimal), defaultdict(Decimal)
    group = group_code = None
    total = None
    for row_no, row in enumerate(rows[start + 1:], start + 2):
        label = row[cols['classe de conta']]
        if norm(label) == 'total de despesas':
            total = money(row[cols['valor pago (r$)']])
            break
        code, title = account(label)
        if not code:
            continue
        if code.count('.') == 1:
            group_code, group = code, title
            continue
        if not group_code or not code.startswith(group_code + '.'):
            raise ValueError(f'Group: despesa {code} sem grupo correspondente na linha {row_no}.')
        paid = money(row[cols['valor pago (r$)']])
        payment = row[cols['pagamento']]
        if payment is None or str(payment).strip() in ('', '-'):
            if paid:
                raise ValueError(f'Group: despesa paga sem data de pagamento na linha {row_no}.')
            continue  # Conta não paga não integra o histórico de caixa.
        description = str(row[cols['descricao']] or '').strip()
        supplier = str(row[cols['fornecedor']] or '').strip().lstrip('.')
        item = {'grupo': group, 'classe': title, 'codigo': code, 'codigo_grupo': group_code,
                'fornecedor': supplier, 'data': date(payment),
                'competencia': month(row[cols['competencia']]),
                'vencimento': date(row[cols['vencimento']]),
                'documento': str(row[cols['numero do documento']] or '') if 'numero do documento' in cols else '',
                'tipo_pgto': '', 'valor_lcto': float(money(row[cols['valor lancado (r$)']])),
                'valor_pago': float(paid), 'descricao': description if description not in ('', '-') else supplier,
                'sistema': 'group', 'linha_origem': row_no}
        items.append(item)
        class_totals[(group, title)] += paid
        group_totals[group] += paid
    if total is None or not items:
        raise ValueError('Group: relatório de despesas sem lançamentos pagos ou total geral.')
    if abs(sum(money(i['valor_pago']) for i in items) - total) > Decimal('0.01'):
        raise ValueError('Group: soma dos pagamentos difere do total das despesas detalhadas.')
    return {'itens': items, 'classe_totais': {k: float(v) for k, v in class_totals.items()},
            'grupo_totais': {k: float(v) for k, v in group_totals.items()},
            'grand_total': float(total), 'nome_condominio': name,
            'periodo': (min(i['data'] for i in items), max(i['data'] for i in items))}


def parse_receipts(path, core):
    rows, name = read(path)
    start, cols = header(rows, ('unidade', 'nn', 'classe de conta', 'competencia',
                               'recebimento', 'valor (r$)', 'valor recebido (r$)'))
    items, excluded = [], []
    reported = None
    # As receitas de fornecedores e o resumo abaixo não são cobranças das unidades.
    for row_no, row in enumerate(rows[start + 1:], start + 2):
        if norm(row[cols['unidade']]).startswith('total de receitas das unidades'):
            reported = (money(row[cols['valor (r$)']]), money(row[cols['valor recebido (r$)']]))
            break
        code, title = account(row[cols['classe de conta']])
        if not code:
            continue
        competence = month(row[cols['competencia']])
        if not competence:
            raise ValueError(f'Group: competência inválida na receita da linha {row_no}.')
        item = {'unidade': str(row[cols['unidade']]).strip(), 'codigo': code,
                'classe': title, 'mes_ref': competence,
                'identificador': str(row[cols['nn']] or '').strip(),
                'lancado': float(money(row[cols['valor (r$)']])),
                'liquidado': float(money(row[cols['valor recebido (r$)']])), 'linha_origem': row_no}
        (excluded if 'exclu' in norm(item['identificador']) else items).append(item)
    if not items:
        raise ValueError('Group: receitas sem cobranças válidas por unidade.')
    if reported is None:
        raise ValueError('Group: subtotal das receitas das unidades não encontrado.')
    for field, expected in zip(('lancado', 'liquidado'), reported):
        if abs(sum(money(i[field]) for i in items + excluded) - expected) > Decimal('0.01'):
            raise ValueError(f'Group: soma das receitas das unidades ({field}) difere do subtotal informado.')
    reference = max((i['mes_ref'] for i in items), key=lambda s: (s[3:], s[:2]))
    current = [i for i in items if i['mes_ref'] == reference]
    seen = set()
    classes = defaultdict(lambda: {'lancado': Decimal(0), 'liquidado': Decimal(0)})
    for item in current:
        # NN identifica o boleto, com uma linha por classe. Não deduplicar por valor.
        if item['identificador'] not in ('', '-'):
            key = (item['unidade'], item['identificador'], item['codigo'], reference)
            if key in seen:
                raise ValueError(f'Group: cobrança repetida da unidade {item["unidade"]}, conta {item["codigo"]}.')
            seen.add(key)
        for field in ('lancado', 'liquidado'):
            classes[item['classe']][field] += money(item[field])
    taxes = sum(v['lancado'] for k, v in classes.items() if
                'condominio' in norm(k) or norm(k).startswith('tx'))
    fund = sum(v['lancado'] for k, v in classes.items() if core._eh_fundo_reserva(k))
    if taxes <= 0:
        raise ValueError('Group: taxa condominial vigente não identificada nas receitas por unidade.')
    return {'nome_condominio': name, 'mes_ref': reference,
            'por_classe': {k: {f: float(v) for f, v in values.items()} for k, values in classes.items()},
            'total_lancado_mes': float(sum(v['lancado'] for v in classes.values())),
            'total_liquidado_mes': float(sum(v['liquidado'] for v in classes.values())),
            'tx_condominio_mensal': float(taxes), 'fundo_reserva_mensal': float(fund),
            'tx_condominio_anual': float(taxes * 12), 'fundo_reserva_anual': float(fund * 12),
            'fixo_anual': float((taxes + fund) * 12), 'itens': items, 'excluidas': excluded}


def load_group_expenses(folder):
    """Group junto com Alma: só as despesas detalhadas são necessárias; receita e
    inadimplência atuais vêm do Alma (José Henrique, 10/2026)."""
    from parsers_alma import balance_from_payments
    des = parse_expenses(Path(folder) / FILES['desbai'])
    return {'bal': balance_from_payments(des['itens']), 'des': des, 'divergencias': []}


REGRA_INAD = 'group_ultimos_2_meses'


def parse_arrears(path):
    """Inadimplência detalhada da Group: mesma regra do Alma (José Henrique, 10/2026).

    Inadimplente = boleto em aberto nos TRÊS meses anteriores ao mês do relatório
    (emissão em outubro → setembro, agosto E julho; José Henrique, 17/11/2026). Com esses meses pagos, débito antigo é
    acordo e não entra. Abate o boleto inteiro mais recente (taxa, fundo, água; sem
    juros/multa). Linha com Recebimento preenchido já foi paga. O relatório não traz
    o nome do condomínio: confere-se o total e o número de unidades declarados.
    """
    from parsers_alma import MESES_INAD, _arrears_window  # import local: parsers_alma também importa daqui
    rows = read_rows(path)
    text = ' '.join(norm(v) for row in rows for v in row if v is not None)
    base = re.search(r'inadimplencia ate:?\s*(\d{2}/\d{2}/\d{4})', text)
    issued = re.search(r'emissao:?\s*(\d{2}/\d{2}/\d{4})', text)
    if 'inadimplencia detalhada' not in text or not base or not issued:
        raise ValueError('Group: envie o relatório "Inadimplência detalhada" original, com filtro e data de emissão.')
    data_base, issued = date(base[1]), date(issued[1])
    window = [m.split('-')[1] + '/' + m.split('-')[0] for m in _arrears_window(issued)]
    start, cols = header(rows, ('unidade', 'nn', 'classe de conta', 'competencia', 'vencimento', 'valor (r$)', 'recebimento'))
    lines, declared = [], None
    for row_no, row in enumerate(rows[start + 1:], start + 2):
        if norm(row[cols['unidade']]).startswith('total inadimplencia das unidades'):
            declared = money(row[cols['valor (r$)']])
            break
        code, title = account(row[cols['classe de conta']])
        if not code:
            continue
        competence = month(row[cols['competencia']])
        if not competence:
            raise ValueError(f'Group: competência inválida na inadimplência da linha {row_no}.')
        received = str(row[cols['recebimento']] or '').strip()
        lines.append({'unidade': str(row[cols['unidade']]).strip(), 'nn': str(row[cols['nn']] or '').strip(),
                      'codigo': code, 'classe': title, 'mes_ref': competence,
                      'vencimento': date(row[cols['vencimento']]), 'valor': money(row[cols['valor (r$)']]),
                      'pago': received not in ('', '-'), 'linha_origem': row_no})
    if declared is None:
        raise ValueError('Group: total da inadimplência das unidades não encontrado.')
    if abs(sum(i['valor'] for i in lines) - declared) > Decimal('0.01'):
        raise ValueError('Group: soma da inadimplência difere do total informado no relatório.')
    units = re.search(r'numero de unidades:?\s*(\d+)', text)
    if units and int(units[1]) != len({i['unidade'] for i in lines}):
        raise ValueError('Group: número de unidades da inadimplência difere das unidades listadas.')
    # Um boleto (NN) tem uma linha por conta; boleto só de acordo não é taxa do mês.
    bills = defaultdict(list)
    for line in lines:
        if 'acordo' not in norm(line['classe']):
            bills[(line['unidade'], line['nn'])].append(line)
    open_bills = defaultdict(dict)
    for (unit, _), bill in bills.items():
        competence = bill[0]['mes_ref']
        if competence in window and not any(i['pago'] for i in bill) and bill[0]['vencimento'] <= data_base:
            open_bills[unit][competence] = bill
    items = []
    for unit, by_month in open_bills.items():
        if set(by_month) != set(window):
            continue
        bill = by_month[window[-1]]
        # Complemento de taxa no mesmo boleto não se abate (usuária 27/11/2026, todos os condomínios).
        abatido = [i for i in bill if 'compl' not in norm(i['classe'])]
        items.append({'unidade': unit, 'classe': 'Boleto (taxa, fundo e água)', 'taxa_condominio': True,
                      'mes_ref': window[-1], 'vencimento': bill[0]['vencimento'],
                      'valor': float(sum(i['valor'] for i in abatido)), 'proj_rec': None, 'meses_atraso': MESES_INAD,
                      'critica': True, 'regra_inad': REGRA_INAD, 'sistema': 'group',
                      'linhas_origem': [i['linha_origem'] for i in bill]})
    total = round(sum(i['valor'] for i in items), 2)
    return {'total': float(declared), 'critica': total, 'recente': round(float(declared) - total, 2),
            'data_base': data_base, 'itens': items, 'unidades_criticas': len(items),
            'unidades_criticas_detalhe': {i['unidade']: {'impacto': i['valor'], 'tx_mensal_media': i['valor'],
                                                       'meses_consecutivos': MESES_INAD} for i in items},
            'impacto_mensal_receita': total, 'meses_considerados': window, 'regra': REGRA_INAD}


def load_group(folder, core):
    folder = Path(folder)
    bal = parse_balance(folder / FILES['balanual'])
    des = parse_expenses(folder / FILES['desbai'])
    rec = parse_receipts(folder / FILES['rec'], core)
    if len({norm(report['nome_condominio']) for report in (bal, des, rec)}) != 1:
        raise ValueError('Group: os três relatórios devem pertencer ao mesmo condomínio.')
    warnings = list(bal['avisos'])
    arrears = parse_arrears(folder / ARREARS_FILE) if (folder / ARREARS_FILE).exists() else None
    if arrears is None:
        warnings.append('Group: relatório de inadimplência não fornecido. O abatimento por inadimplência não foi calculado; isso não comprova ausência de débitos.')
    elif arrears['data_base'].strftime('%m/%Y') != bal['meses'][-1]:
        warnings.append(f'Group: inadimplência apurada até {arrears["data_base"]:%d/%m/%Y}; o balancete termina em {bal["meses"][-1]}.')
    if rec['excluidas']:
        warnings.append(f'Group: {len(rec["excluidas"])} linhas de cobranças excluídas das unidades foram retiradas da base da receita.')
    if rec['mes_ref'] != bal['meses'][-1]:
        warnings.append(f'Group: receita fixa baseada em {rec["mes_ref"]}; o balancete termina em {bal["meses"][-1]}. Confirme se a cobrança ainda é vigente.')
    labels = bal['meses']
    detail = defaultdict(Decimal)
    for item in des['itens']:
        label = item['data'].strftime('%m/%Y')
        if label not in labels:
            raise ValueError(f'Group: pagamento em {label} fora do período do balancete.')
        detail[(item['codigo'], label)] += money(item['valor_pago'])
    codes = {r['codigo'] for r in bal['despesas']}
    for item in des['itens']:
        if item['codigo'] not in codes:
            item['classificacao_pendente'] = True
    differences = []
    for row in bal['despesas']:
        for label, value in zip(labels, row['monthly']):
            delta = detail.pop((row['codigo'], label), Decimal(0)) - money(value)
            if abs(delta) > Decimal('0.01'):
                differences.append(f'{row["codigo"]} ({label}): diferença R$ {delta:.2f}')
    differences.extend(f'{code} ({label}): pagamento R$ {value:.2f} sem conta no balancete'
                       for (code, label), value in detail.items() if abs(value) > Decimal('0.01'))
    if differences:
        warnings.append('Group: diferenças entre balancete e pagamentos por conta/mês: ' + '; '.join(differences))
    return {'bal': bal, 'des': des, 'rec': rec, 'sin': {'grand_total': None}, 'inad': arrears,
            'divergencias': warnings, 'cobertura': {label: 'group' for label in labels}}
