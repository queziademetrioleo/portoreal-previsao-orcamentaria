"""Leitores determinísticos e consolidação do fluxo Condo21 + Almah."""
import calendar
import datetime as dt
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import openpyxl
import pdfplumber

MONEY = re.compile(r'(?<![\w/])(-?\d[\d.]*,\d{2})(?!\d)')
MONTH = re.compile(r'\b(\d{2}/\d{4})\b')
FIN_ACCOUNT_ALIASES = {
    'manutencao do sistema de gas (aquisicao de gas glp)': 'manutencao do sistema de gas',
}


def norm(value):
    text = unicodedata.normalize('NFD', str(value or '').strip().lower())
    return ' '.join(''.join(c for c in text if unicodedata.category(c) != 'Mn').split())


def number(value):
    if isinstance(value, (float, int)):
        return float(value)
    return float(str(value or '0').replace('.', '').replace(',', '.').strip())


def month_key(label):
    return dt.datetime.strptime(label, '%m/%Y').strftime('%Y-%m')


def month_label(key):
    return dt.datetime.strptime(key, '%Y-%m').strftime('%m/%Y')


def months_between(start, end):
    first = dt.datetime.strptime(start, '%Y-%m').date()
    last = dt.datetime.strptime(end, '%Y-%m').date()
    if first > last:
        raise ValueError('O início do período deve ser anterior ao fim.')
    result = []
    while first <= last:
        result.append(first.strftime('%Y-%m'))
        first = dt.date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return result


def _merge_wrapped_balance_lines(lines):
    result = []
    previous = None
    for line in lines:
        text = line['text'].strip()
        matches = list(MONEY.finditer(result[-1])) if result else []
        if (previous and matches and not MONEY.search(text)
                and abs(line['x0'] - previous['x0']) <= 2
                and 0 < line['top'] - previous['top'] <= 12
                and result[-1][:matches[0].start()].strip()):
            offset = matches[0].start()
            result[-1] = result[-1][:offset].rstrip() + ' ' + text + ' ' + result[-1][offset:]
        else:
            result.append(text)
        previous = line
    return result


def pdf_lines(path, join_wrapped=False):
    with pdfplumber.open(path) as pdf:
        lines = []
        for page_no, page in enumerate(pdf.pages, 1):
            page = page.dedupe_chars()
            text_lines = (_merge_wrapped_balance_lines(page.extract_text_lines()) if join_wrapped
                          else (page.extract_text() or '').splitlines())
            lines.extend((page_no, line.strip()) for line in text_lines)
    if not lines:
        raise ValueError('PDF sem texto legível. Envie o relatório exportado pelo Almah.')
    return lines


def group_name(name):
    aliases = {
        'despesas com pessoal': 'Despesas com Pessoal',
        'tarifas publicas': 'Tarifas Públicas',
        'contratos': 'Contratos',
        'despesas diversas': 'Despesas Diversas',
        'despesas administrativas': 'Despesas Administrativas',
        'despesas cartoriais e honorarios': 'Despesas Cartoriais e Honorários',
        'receitas operacionais': 'Receitas Operacionais',
        'manutencoes (mao de obra / servicos)': 'Conservação',
        'materiais de manutencao': 'Conservação',
        'conservacao e limpeza': 'Conservação',
        'seguros': 'Despesas Diversas',
        'despesas com obras / benfeitorias': 'Despesas com Obras/Benfeitorias',
        'tarifas bancarias': 'Tarifas Bancárias.',
    }
    return aliases.get(norm(name), name)


# FIN00801: cada receita do boleto sai da sua própria linha de receita
# (José Henrique, 04/11/2026). Fora: multa, juros, acordo, taxa extra,
# complemento e fundo de obras — não compõem a receita ordinária.
PARTES_INAD = {'taxa': 'Taxa de condomínio', 'fundo': 'Fundo de reserva', 'agua': 'Água', 'gas': 'Gás'}


def _parte_inadimplencia(receita):
    text = norm(receita)
    if 'complemento' in text or 'extra' in text:
        return None
    if text.startswith(('taxa de condominio', 'taxa condominial', 'cota condominial', 'tx. condominio', 'tx condominio')):
        return 'taxa'
    if text.startswith('fundo de reserva'):
        return 'fundo'
    if re.search(r'\bagua\b', text):
        return 'agua'
    if re.search(r'\bgas\b', text):
        return 'gas'
    return None


# Inadimplente = deve os 3 meses anteriores ao mês do relatório (José Henrique, 17/11/2026;
# antes eram 2). Os identificadores de regra ('..._2_meses_...') ficam como estão: são chaves
# gravadas nas sessões salvas.
MESES_INAD = 3


def _arrears_window(base, n=MESES_INAD):
    """Os n meses anteriores ao mês de `base`, do mais antigo ao mais recente ('AAAA-MM')."""
    day = base.replace(day=1) - dt.timedelta(days=1)
    meses = []
    for _ in range(n):
        meses.append(day.strftime('%Y-%m'))
        day = day.replace(day=1) - dt.timedelta(days=1)
    return meses[::-1]


def read_arrears_fin(path):
    """FIN00801 (Contas a Receber, XLSX): mesma regra do PDF de inadimplência
    (deve os três meses anteriores ao mês do relatório → abate o boleto mais
    recente), mas o boleto vem separado por receita, então o abatimento sai
    de cada receita: taxa da taxa, fundo do fundo, água da água, gás do gás.
    Mês do relatório = data de exportação gravada no arquivo."""
    with open(path, 'rb') as source:
        wb = openpyxl.load_workbook(source, data_only=True)
    try:
        rows = [tuple(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
        created = wb.properties.created
    finally:
        wb.close()
    head = next((i for i, r in enumerate(rows)
                 if {'receita', 'status', 'vencimento', 'unidade'} <= {norm(c) for c in r if c}), None)
    if head is None:
        raise ValueError('Inadimplência Almah (FIN00801): cabeçalho com Unidade, Status, Vencimento e Receita não encontrado.')
    col = {norm(c): i for i, c in enumerate(rows[head]) if c}

    def cell(row, name):
        i = col.get(name)
        return row[i] if i is not None and i < len(row) else None

    def as_date(value):
        if isinstance(value, dt.datetime):
            return value.date()
        if isinstance(value, dt.date):
            return value
        return dt.datetime.strptime(str(value).strip(), '%d/%m/%Y').date()

    boletos, current = [], None
    for row_no, row in enumerate(rows[head + 1:], head + 2):
        receita = cell(row, 'receita')
        if cell(row, 'status'):
            try:
                due = as_date(cell(row, 'vencimento'))
            except (TypeError, ValueError):
                raise ValueError(f'Inadimplência Almah (FIN00801): vencimento ilegível na linha {row_no}.')
            unit = ' '.join(str(v).strip() for v in (cell(row, 'bloco'), cell(row, 'unidade')) if v)
            doc = str(cell(row, 'doc/descricao') or '')
            competence = MONTH.search(doc)
            current = {'unidade': unit, 'vencimento': due, 'linha': row_no,
                       'mes': month_key(competence[1]) if competence else due.strftime('%Y-%m'),
                       'status': norm(cell(row, 'status')), 'partes': defaultdict(float),
                       'fora': defaultdict(float), 'pago': 0.0}
            boletos.append(current)
        if current is None or not receita:
            continue
        if norm(receita) == 'total':
            current['pago'] += number(cell(row, 'valor pago') or 0)
            current = None
            continue
        value = number(cell(row, 'valor') or 0)
        part = _parte_inadimplencia(receita)
        (current['partes'] if part else current['fora'])[part or str(receita).strip()] += value
    if not boletos and not any(norm(cell(r, 'receita')) == 'total' for r in rows[head + 1:]):
        raise ValueError('Inadimplência Almah (FIN00801): nenhum boleto reconhecido; envie o relatório exportado do Almah.')

    if isinstance(created, dt.datetime):
        base = created.date()
    elif boletos:  # sem data de exportação: mês seguinte ao último vencimento
        last = max(b['vencimento'] for b in boletos)
        base = (last.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    else:
        base = dt.date.today()
    meses = _arrears_window(base)
    end = meses[-1]
    window = set(meses)
    owed, latest = defaultdict(set), {}
    for b in boletos:
        total = sum(b['partes'].values()) + sum(b['fora'].values())
        if b['mes'] not in window or b['vencimento'] > base or total - b['pago'] <= 0.005:
            continue
        if sum(b['partes'].values()) <= 0.005:
            continue  # boleto só de acordo/taxa extra não conta
        owed[b['unidade']].add(b['mes'])
        if b['unidade'] not in latest or latest[b['unidade']]['mes'] < b['mes']:
            latest[b['unidade']] = b
    items = []
    for unit, b in latest.items():
        if owed[unit] != window:
            continue
        partes = {k: round(v, 2) for k, v in b['partes'].items() if abs(v) > 0.005}
        valor = round(sum(partes.values()), 2)
        items.append({'unidade': unit, 'taxa_condominio': True,
                      'classe': 'Boleto: ' + ' + '.join(PARTES_INAD[k].lower() if i else PARTES_INAD[k]
                                                         for i, k in enumerate(k for k in PARTES_INAD if k in partes)),
                      'partes': partes, 'fora_do_abatimento': {k: round(v, 2) for k, v in b['fora'].items()},
                      'mes_ref': month_label(b['mes']), 'vencimento': b['vencimento'], 'valor': valor,
                      'valor_original_titulo': valor, 'proj_rec': valor,
                      'meses_atraso': MESES_INAD, 'critica': True,
                      'regra_inad': 'misto_ultimos_2_meses_alma', 'sistema': 'alma',
                      'arquivo': Path(path).name, 'linha': b['linha']})
    total = round(sum(i['valor'] for i in items), 2)
    return {'total': total, 'critica': total, 'recente': 0.0, 'data_base': base,
            'itens': items, 'unidades_criticas': len(items),
            'unidades_criticas_detalhe': {i['unidade']: {'impacto': i['valor'],
                'tx_mensal_media': i['valor'], 'meses_consecutivos': i['meses_atraso']} for i in items},
            'impacto_mensal_receita': total, 'meses_considerados': [month_label(m) for m in meses],
            'regra': 'misto_ultimos_2_meses_alma', 'formato': 'fin00801'}


def read_arrears(path):
    """Inadimplente = deve os TRÊS meses anteriores ao mês do relatório.

    Ex.: relatório de outubro → deve setembro, agosto E julho. Débito antigo com os
    meses recentes pagos indica acordo e não entra (José Henrique, 10/2026).
    Abate o boleto inteiro da unidade (taxa, fundo de reserva e água): são as
    taxas que ela deixa de pagar (José Henrique, 10/2026). Assim não depende
    do REC do sistema anterior para a taxa individual.
    """
    try:
        with open(path, 'rb') as handle:
            fin00801 = handle.read(4) == b'PK\x03\x04'  # FIN00801 (XLSX), mesmo campo do PDF
    except OSError:
        fin00801 = False
    if fin00801:
        return read_arrears_fin(path)
    lines = pdf_lines(path)
    text = '\n'.join(line for _, line in lines)
    match = re.search(r'Boletos em\s+(\d{2}/\d{2}/\d{4})', text)
    if not match:
        raise ValueError('Inadimplência Almah: data-base não identificada.')
    base = dt.datetime.strptime(match[1], '%d/%m/%Y').date()
    meses = _arrears_window(base)
    window = set(meses)
    owed = defaultdict(set)
    latest = {}
    historical_count = 0
    for page, line in lines:
        # COMPTO. pode ser texto (ex.: REF. MÊS); vencimento determina o mês nesse caso.
        row = re.match(r'(.+?)\s+(BC|BL)\s+(.+?)\s+(\d{2}/\d{2}/\d{4})\s+(.+)', line)
        if not row:
            continue
        historical_count += 1
        due = dt.datetime.strptime(row[4], '%d/%m/%Y').date()
        competence = MONTH.search(row[3])
        month = month_key(competence[1]) if competence else due.strftime('%Y-%m')
        values = MONEY.findall(row[5])
        if len(values) < 2:
            raise ValueError(f'Inadimplência Almah: valores ilegíveis na página {page}.')
        original, paid = number(values[0]), number(values[1])
        if month not in window or due > base or original - paid <= 0.005:
            continue
        unit = row[1].strip()
        owed[unit].add(month)
        # taxa_condominio: o boleto inteiro é o que se abate (o filtro da tela procura "condom").
        item = {'unidade': unit, 'classe': 'Boleto (taxa, fundo e água)', 'taxa_condominio': True, 'mes_ref': month_label(month),
                'vencimento': due, 'valor': original, 'valor_original_titulo': original,
                'proj_rec': original, 'meses_atraso': MESES_INAD,
                'critica': True, 'regra_inad': 'misto_ultimos_2_meses_alma',
                'sistema': 'alma', 'arquivo': Path(path).name, 'pagina': page}
        if unit not in latest or month_key(latest[unit]['mes_ref']) < month:
            latest[unit] = item
    if not historical_count and '0 registro' not in norm(text) and '0 unidade' not in norm(text):
        raise ValueError('Inadimplência Almah: nenhum título reconhecido; confira o formato do PDF.')
    items = [item for unit, item in latest.items() if owed[unit] == window]
    total = round(sum(i['valor'] for i in items), 2)
    return {'total': total, 'critica': total, 'recente': 0.0, 'data_base': base,
            'itens': items, 'unidades_criticas': len(items),
            'unidades_criticas_detalhe': {i['unidade']: {'impacto': i['valor'],
                'tx_mensal_media': i['valor'], 'meses_consecutivos': i['meses_atraso']} for i in items},
            'impacto_mensal_receita': total, 'meses_considerados': [month_label(m) for m in meses],
            'regra': 'misto_ultimos_2_meses_alma'}


def read_plan(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(wb.active.values)
    finally:
        wb.close()
    header = {norm(v): i for i, v in enumerate(rows[0])}
    if not {'classificacao', 'descricao'} <= header.keys():
        raise ValueError('Plano de contas deve conter Classificação e Descrição.')
    accounts, groups = defaultdict(list), {}
    for row in rows[1:]:
        code = str(row[header['classificacao']] or '').strip()
        name = str(row[header['descricao']] or '').strip()
        if not code or not name:
            continue
        if code.count('.') < 4:
            groups[code] = name
        else:
            parent = groups.get(code.rsplit('.', 1)[0])
            if parent:
                accounts[norm(name)].append({'codigo': code, 'grupo': group_name(parent)})
    return accounts


def read_internal_plan():
    """Contexto de classificação versionado com a aplicação, sem upload por sessão."""
    path = Path(__file__).resolve().parent / 'data' / 'plano_contas_alma.json'
    return json.loads(path.read_text(encoding='utf-8'))['contas']


def read_balance(path):
    lines = pdf_lines(path, join_wrapped=True)
    text = '\n'.join(line for _, line in lines)
    period = re.search(r'Período\s*(\d{2}/\d{4})\s*até\s*(\d{2}/\d{4})', text, re.I)
    if not period:
        raise ValueError('Demonstrativo Almah: período não identificado.')
    keys = months_between(month_key(period[1]), month_key(period[2]))
    count = len(keys)
    result = {'receitas': [], 'despesas': [], 'meses': [month_label(m) for m in keys],
              'n_meses': count, 'saldo_inicial': None, 'saldo_final': None}
    section, group = None, None
    totals = {}
    for page, line in lines:
        n = norm(line)
        if '(+) receitas' in n:
            section, group = 'receitas', None
            continue
        if '(-) despesas' in n:
            section, group = 'despesas', None
            continue
        if '(=) saldo' in n:
            section = None
        if not section or any(s in n for s in ('emitido em', 'empreendimentos', 'rua jorge',
                                               'centro -', 'total media', 'periodo')):
            continue
        if MONTH.search(line) or re.search(r'\d{2}\.\d{3}\.\d{3}/\d{4}', line):
            continue
        matches = list(MONEY.finditer(line))
        if not matches:
            if n and not n.startswith(('por periodo', 'condominio')):
                group = group_name(line)
            continue
        label = line[:matches[0].start()].strip()
        values = [number(m[1]) for m in matches]
        if not label:  # subtotal
            continue
        if norm(label) == 'total geral':
            if len(values) != count + 2:
                raise ValueError('Demonstrativo Almah: colunas do total incompatíveis com o período.')
            totals[section] = values[count]
            continue
        if len(values) != count + 2 or not group:
            raise ValueError(f'Demonstrativo Almah: linha não reconhecida na página {page}: {label}')
        monthly = values[:count]
        if abs(sum(monthly) - values[count]) > 0.02:
            raise ValueError(f'Demonstrativo Almah: total da conta {label} não confere.')
        result[section].append({'grupo': group, 'classe': label, 'monthly': monthly,
                                'total': values[count], 'media': values[count] / count,
                                'n_meses': sum(abs(v) > 0.005 for v in monthly),
                                'sistema': 'alma', 'arquivo': Path(path).name, 'pagina': page})
    for kind in ('receitas', 'despesas'):
        computed = round(sum(r['total'] for r in result[kind]), 2)
        if kind not in totals or abs(computed - totals[kind]) > 0.02:
            raise ValueError(f'Demonstrativo Almah: total de {kind} não confere com as contas lidas.')
        result['total_' + kind] = computed
    return result


def read_fin(path, plan, pdf_accounts):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(wb.active.values)
    finally:
        wb.close()
    header = {norm(v): i for i, v in enumerate(rows[0])}
    needed = {'despesa', 'valor pago', 'data pagto', 'fornecedor'}
    if not needed <= header.keys():
        raise ValueError('FIN Almah: faltam colunas Despesa, Valor Pago, Data Pagto ou Fornecedor.')
    # Exportação só de contas pagas vem sem Status (Forte Way, 10/2026):
    # aí toda linha com Data Pagto é pagamento.
    has_status = 'status' in header
    items, report_total = [], None
    # Pagamento dividido (Forte Way, 10/2026): partes sem Data Pagto seguidas de
    # uma linha "TOTAL" com data e fornecedor do pagamento. As partes herdam
    # esses dados; a linha "Total" sem data é o total do relatório.
    split_parts = []

    def parse_date(value):
        if isinstance(value, dt.datetime):
            return value.date()
        if isinstance(value, dt.date):
            return value
        return dt.datetime.strptime(str(value).strip(), '%d/%m/%Y').date()

    def add_item(account, row_get, source_get, date, index):
        candidates = plan.get(norm(account), [])
        account_key = FIN_ACCOUNT_ALIASES.get(norm(account), norm(account))
        group = pdf_accounts.get(account_key) or (candidates[0]['grupo'] if len(candidates) == 1 else None)
        group = group or 'Classes a revisar'
        supplier = str(source_get('fornecedor') or '').strip()
        items.append({'grupo': group, 'classe': account, 'data': date,
                      'fornecedor': supplier, 'descricao': str(source_get('descricao') or supplier),
                      'tipo_pgto': str(source_get('forma pgto.') or ''),
                      'valor_lcto': number(row_get('valor')), 'valor_pago': number(row_get('valor pago')),
                      'documento': str(source_get('doc') or ''), 'parcela': str(row_get('parcela') or ''),
                      'status': str(row_get('status') or (split_parts[0][1]('status') if split_parts else '') or ''),
                      'sistema': 'alma',
                      'arquivo': Path(path).name, 'linha': index,
                      'classificacao_pendente': group == 'Classes a revisar'})

    # Com Status (Cidade de Cabo Frio, 11/2026): pagamento com multa/juros vem
    # assim — linha "Pago" sem data, linhas MULTA/JUROS sem Status e a linha
    # "TOTAL" com data e fornecedor. Multa e juros entram como pagamento.
    skipping_group = False  # partes de um lançamento não pago

    for index, row in enumerate(rows[1:], 2):
        def get(name, row=row):
            return row[header[name]] if name in header else None
        account = str(get('despesa') or '').strip()
        if norm(account) == 'total':
            if split_parts and get('data pagto'):
                value = number(get('valor pago'))
                if abs(sum(number(part_get('valor pago')) for _, part_get, _ in split_parts) - value) > 0.02:
                    raise ValueError(f'FIN Almah: partes do pagamento não somam o TOTAL da linha {index}.')
                for part_account, part_get, part_index in split_parts:
                    add_item(part_account, part_get, get, parse_date(get('data pagto')), part_index)
                split_parts = []
            elif skipping_group:
                pass
            else:
                report_total = number(get('valor pago'))
            skipping_group = False
            continue
        if not account:
            continue
        status = norm(get('status')) if has_status else ''
        continuation = has_status and not status
        if continuation:
            if split_parts:
                split_parts.append((account, get, index))
            continue
        if has_status and split_parts:
            raise ValueError(f'FIN Almah: pagamento sem Data Pagto na linha {split_parts[0][2]}.')
        skipping_group = False
        paid = status.startswith('pago') if has_status else True
        date = get('data pagto')
        if not date:
            if paid:
                split_parts.append((account, get, index))
            else:
                skipping_group = True
            continue
        if not paid:
            continue
        add_item(account, get, get, parse_date(date), index)
    if split_parts:
        raise ValueError(f'FIN Almah: pagamento sem Data Pagto na linha {split_parts[0][2]}.')
    total = round(sum(i['valor_pago'] for i in items), 2)
    if report_total is not None and abs(total - report_total) > 0.02:
        raise ValueError('FIN Almah: total pago não confere com os pagamentos lidos.')
    if not items:
        raise ValueError('FIN Almah não contém pagamentos com Data Pagto.')
    return items


def _xlsx_rows(path):
    """Linhas de uma planilha lidas direto do XML: o "Rateio por Unidade" do
    Alma tem estilos que o openpyxl recusa (Fill inválido)."""
    import zipfile
    import xml.etree.ElementTree as ET
    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared = []
        if 'xl/sharedStrings.xml' in names:
            for item in ET.fromstring(archive.read('xl/sharedStrings.xml')).iter(ns + 'si'):
                shared.append(''.join(t.text or '' for t in item.iter(ns + 't')))
        sheet = sorted(n for n in names if n.startswith('xl/worksheets/sheet'))[0]
        root = ET.fromstring(archive.read(sheet))
    rows = []
    for row in root.iter(ns + 'row'):
        values = {}
        for cell in row.findall(ns + 'c'):
            column = re.match(r'[A-Z]+', cell.get('r'))[0]
            inline, value = cell.find(ns + 'is'), cell.find(ns + 'v')
            if inline is not None:
                text = ''.join(t.text or '' for t in inline.iter(ns + 't'))
            elif value is None:
                continue
            elif cell.get('t') == 's':
                text = shared[int(value.text)]
            else:
                text = value.text
            values[column] = text
        if values:
            width = max(sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(col))) for col in values)
            rows.append([values.get(_column_name(i)) for i in range(1, width + 1)])
    return rows


def _column_name(index):
    name = ''
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def read_unit_apportionment(path):
    """"Rateio por Unidade" (XLSX) do Alma: alternativa ao Contas a receber.

    Colunas entre VENCIMENTO e TOTAL são as contas de receita (cota condominial,
    fundo de reserva, chamada de capital...). Última linha = totais.
    Devolve a mesma estrutura de read_receivables (Forte Way, 10/2026)."""
    rows = _xlsx_rows(path)
    header = [norm(v) for v in rows[0]]
    try:
        due, last = header.index('vencimento'), header.index('total')
    except ValueError:
        raise ValueError('Rateio por Unidade Almah: faltam as colunas VENCIMENTO e TOTAL.') from None
    unit = header.index('unidade') if 'unidade' in header else None
    labels = [str(v).strip() for v in rows[0][due + 1:last]]
    if not labels:
        raise ValueError('Rateio por Unidade Almah: nenhuma conta de receita entre VENCIMENTO e TOTAL.')

    def amount(value):
        text = str(value or '').strip()
        return 0.0 if text in ('', '-') else number(text)

    sums, months, declared = [0.0] * len(labels), set(), None
    for index, row in enumerate(rows[1:], 2):
        row = row + [None] * (len(header) - len(row))
        values = [amount(v) for v in row[due + 1:last]]
        if not row[due] and (unit is None or not row[unit]):
            declared = values  # linha de totais ("33 UNIDADE(S)")
            continue
        if abs(sum(values) - amount(row[last])) > 0.02:
            raise ValueError(f'Rateio por Unidade Almah: linha {index} não soma o TOTAL.')
        if any(abs(v) > 0.005 for v in values):
            months.add(str(row[due]).strip()[3:])
        sums = [s + v for s, v in zip(sums, values)]
    if len(months) != 1:
        raise ValueError('Rateio por Unidade Almah: exporte um único mês de vencimento.')
    if declared is None or any(abs(s - d) > 0.02 for s, d in zip(sums, declared)):
        raise ValueError('Rateio por Unidade Almah: total não confere com as unidades lidas.')
    accounts = {label: {'lancado': round(s, 2), 'liquidado': 0.0}
                for label, s in zip(labels, sums) if abs(s) > 0.005}
    total = round(sum(v['lancado'] for v in accounts.values()), 2)
    tax = sum(v['lancado'] for k, v in accounts.items() if 'condomini' in norm(k))
    reserve = sum(v['lancado'] for k, v in accounts.items() if 'fundo' in norm(k) and 'reserva' in norm(k))
    return {'mes_ref': months.pop(), 'nome_condominio': None, 'por_classe': accounts,
            'total_lancado_mes': total, 'total_liquidado_mes': 0.0,
            'tx_condominio_mensal': round(tax, 2), 'fundo_reserva_mensal': round(reserve, 2),
            'tx_condominio_anual': round(tax * 12, 2), 'fundo_reserva_anual': round(reserve * 12, 2),
            'fixo_anual': round((tax + reserve) * 12, 2), 'sistema': 'alma', 'formato': 'rateio_unidade'}


def read_receivables(path):
    """Contas a receber agrupado por conta (PDF) ou Rateio por Unidade (XLSX):
    o campo aceita um OU outro; o formato é reconhecido pelo conteúdo."""
    with open(path, 'rb') as handle:
        if handle.read(4) == b'PK\x03\x04':
            return read_unit_apportionment(path)
    lines = pdf_lines(path)
    text = '\n'.join(line for _, line in lines)
    period = re.search(r'Data Vencimento\s+(\d{2}/\d{2}/\d{4})\s+até\s+(\d{2}/\d{2}/\d{4})', text)
    if not period:
        # Monte Alegre (28/11/2026): o "Por período agrupado por contas" foi
        # anexado também neste campo e a tela pedia "um único mês", sem dizer
        # que o arquivo era outro relatório.
        if 'por periodo agrupado por contas' in norm(text):
            raise ValueError('Contas a receber Almah: o arquivo enviado é o "Por período agrupado por contas" '
                             '(demonstrativo). Anexe aqui o "Contas a receber agrupado por conta" de um único mês '
                             'ou o "Rateio por Unidade" (XLSX).')
        raise ValueError('Contas a receber Almah: não encontrei "Data Vencimento ... até ..." no PDF. '
                         'Anexe o "Contas a receber agrupado por conta" de um único mês ou o "Rateio por Unidade" (XLSX).')
    if period[1][3:] != period[2][3:]:
        raise ValueError('Contas a receber Almah: selecione um único mês de vencimento.')
    accounts, in_table = {}, False
    declared_total = None
    for _, line in lines:
        if 'CONTA DE RECEITA' in line:
            in_table = True
            continue
        if not in_table or line.startswith('Emitido em'):
            continue
        matches = list(MONEY.finditer(line))
        if len(matches) != 3:
            continue
        label = line[:matches[0].start()].strip()
        if not label:
            declared_total = number(matches[0][1])
            continue
        accounts[label] = {'lancado': number(matches[0][1]), 'liquidado': number(matches[1][1])}
    total = round(sum(v['lancado'] for v in accounts.values()), 2)
    if not accounts or declared_total is None or abs(total - declared_total) > 0.02:
        raise ValueError('Contas a receber Almah: total não confere com as contas lidas.')
    tax = sum(v['lancado'] for k, v in accounts.items() if 'condominio' in norm(k))
    reserve = sum(v['lancado'] for k, v in accounts.items() if 'fundo' in norm(k) and 'reserva' in norm(k))
    return {'mes_ref': period[1][3:], 'nome_condominio': None, 'por_classe': accounts,
            'total_lancado_mes': total, 'total_liquidado_mes': sum(v['liquidado'] for v in accounts.values()),
            'tx_condominio_mensal': round(tax, 2), 'fundo_reserva_mensal': round(reserve, 2),
            'tx_condominio_anual': round(tax * 12, 2), 'fundo_reserva_anual': round(reserve * 12, 2),
            'fixo_anual': round((tax + reserve) * 12, 2), 'sistema': 'alma'}


def consolidate_balances(condo, alma, start=None, end=None):
    condo_keys = [month_key(m) for m in condo['meses']]
    alma_keys = [month_key(m) for m in alma['meses']]
    # O balanual da migração lista meses futuros zerados: não são cobertura.
    condo_covered = {key for idx, key in enumerate(condo_keys)
                     if any(abs(r['monthly'][idx]) > 0.005
                            for kind in ('receitas', 'despesas') for r in condo[kind])}
    # O demonstrativo Alma exportado para o ano todo lista zerados os meses
    # anteriores à migração (Forte Way, 10/2026): também não são cobertura.
    active = [key for idx, key in enumerate(alma_keys)
              if any(abs(r['monthly'][idx]) > 0.005 for kind in ('receitas', 'despesas') for r in alma[kind])]
    alma_covered = {key for key in alma_keys if active and active[0] <= key <= active[-1]}
    all_keys = sorted(condo_covered | alma_covered)
    keys = months_between(start or all_keys[0], end or all_keys[-1])
    # Mês da migração com lançamentos nos dois sistemas (Forte Way: tarifa em
    # 07 e 08/2026): os valores se complementam e são somados por conta
    # (José Henrique, 22/10/2026). Fica só um aviso para conferência na tela.
    overlap = sorted(set(keys) & condo_covered & alma_covered)
    missing = set(keys) - set(all_keys)
    if missing:
        raise ValueError('Faltam dados para os meses: ' + ', '.join(map(month_label, sorted(missing))))
    aliases = {'taxa de condominio': 'tx. condominio', 'fundo de reserva': 'fundo reserva',
               'consultoria, medicina e seg. do trabalho': 'consult., medicina e seg. do trabalho',
               'manutencao jardim': 'manutencao de jardim', 'manutencao portao / porta': 'manutencao portao',
               'contrato de manutencao (geral)': 'contrato de manutencao'}
    def canonical(name):
        return aliases.get(norm(name), norm(name))
    original_names = {canonical(r['classe']): r['classe'] for kind in ('receitas', 'despesas') for r in condo[kind]}
    result = {'meses': [month_label(m) for m in keys], 'n_meses': len(keys),
              'saldo_inicial': None, 'saldo_final': None, 'sobreposicao': []}
    for key in overlap:
        def total(source, source_keys):
            index = source_keys.index(key)
            return round(sum(r['monthly'][index] for kind in ('receitas', 'despesas') for r in source[kind]), 2)
        result['sobreposicao'].append({'mes': month_label(key), 'condo21': total(condo, condo_keys),
                                       'alma': total(alma, alma_keys)})
    for kind in ('receitas', 'despesas'):
        merged = {}
        for source, source_keys in ((condo, condo_keys), (alma, alma_keys)):
            for row in source[kind]:
                cls = canonical(row['classe'])
                group = group_name(row['grupo'] or 'Classes a revisar')
                identity = (norm(group), cls)
                target = merged.setdefault(identity, {'grupo': group,
                    'classe': original_names.get(cls, row['classe']), 'monthly': [0.0] * len(keys)})
                for index, key in enumerate(source_keys):
                    if key in keys:
                        target['monthly'][keys.index(key)] += row['monthly'][index]
        result[kind] = []
        for row in merged.values():
            row['monthly'] = [round(v, 2) for v in row['monthly']]
            row['total'] = round(sum(row['monthly']), 2)
            row['media'] = row['total'] / len(keys)
            row['n_meses'] = sum(abs(v) > 0.005 for v in row['monthly'])
            if row['n_meses']:
                result[kind].append(row)
        result['total_' + kind] = round(sum(r['total'] for r in result[kind]), 2)
    return result, keys, {key: 'condo21+alma' if key in overlap else 'alma' if key in alma_covered else 'condo21'
                          for key in keys}


def balance_from_payments(items):
    """Demonstrativo de despesas (conta × mês) somado dos pagamentos detalhados.

    Com o Alma no conjunto, o sistema anterior só contribui com despesas; receita
    e inadimplência atuais vêm do Alma. O balanual/balancete repetia os mesmos
    valores (conferido centavo a centavo no Santorini e no Berlin, 10/2026).
    """
    if not items:
        raise ValueError('Despesas detalhadas do sistema anterior sem pagamentos no período.')
    keys = months_between(*(f(i['data'].strftime('%Y-%m') for i in items) for f in (min, max)))
    rows = {}
    for item in items:
        row = rows.setdefault((item['grupo'], item['classe']), {
            'grupo': item['grupo'], 'classe': item['classe'], 'monthly': [0.0] * len(keys)})
        row['monthly'][keys.index(item['data'].strftime('%Y-%m'))] += float(item['valor_pago'])
    despesas = []
    for row in rows.values():
        row['monthly'] = [round(v, 2) for v in row['monthly']]
        row['total'] = round(sum(row['monthly']), 2)
        row['media'] = row['total'] / len(keys)
        row['n_meses'] = sum(abs(v) > 0.005 for v in row['monthly'])
        despesas.append(row)
    return {'meses': [month_label(k) for k in keys], 'n_meses': len(keys), 'receitas': [],
            'despesas': despesas, 'total_receitas': 0.0,
            'total_despesas': round(sum(r['total'] for r in despesas), 2),
            'saldo_inicial': None, 'saldo_final': None}


def load_mixed(folder, core):
    root = Path(folder)
    config = json.loads((root / 'importacao.json').read_text()) if (root / 'importacao.json').exists() else {}
    condo_items = core.parse_desbai(str(root / 'desbai06.xls'))['itens']
    condo = balance_from_payments(condo_items)
    alma = read_balance(root / 'alma_bal.pdf')
    bal, keys, coverage = consolidate_balances(condo, alma, config.get('periodo_inicio'), config.get('periodo_fim'))
    plan = read_internal_plan()
    pdf_accounts = {norm(r['classe']): r['grupo'] for r in alma['despesas']}
    alma_items = read_fin(root / 'alma_fin.xlsx', plan, pdf_accounts)
    # Nomes canônicos usados no balanço também precisam ser usados nos detalhes.
    aliases = {'manutencao jardim': 'manutencao de jardim',
               'manutencao portao / porta': 'manutencao portao',
               'contrato de manutencao (geral)': 'contrato de manutencao',
               'consultoria, medicina e seg. do trabalho': 'consult., medicina e seg. do trabalho',
               'manutencao do sistema de gas (aquisicao de gas glp)': 'manutencao do sistema de gas'}
    names = {norm(r['classe']): r['classe'] for r in bal['despesas']}
    items = []
    for source, source_items in (('condo21', condo_items), ('alma', alma_items)):
        for item in source_items:
            key = item['data'].strftime('%Y-%m')
            if key not in keys:
                continue
            item['sistema'] = source
            item.setdefault('arquivo', 'desbai06.xls')
            item['grupo'] = group_name(item['grupo'] or 'Classes a revisar')
            item['classe'] = names.get(aliases.get(norm(item['classe']), norm(item['classe'])), item['classe'])
            items.append(item)
    warnings = [f"{o['mes']}: lançamentos nos dois sistemas (Condo21 R$ {o['condo21']:.2f}; Alma R$ {o['alma']:.2f}); "
                'os valores foram somados por conta.' for o in bal.get('sobreposicao') or []]
    known = {(norm(r['grupo']), norm(r['classe'])): r for r in bal['despesas']}
    for item in items:
        identity = (norm(item['grupo']), norm(item['classe']))
        if identity not in known:
            item['classificacao_pendente'] = True
            target = {'grupo': item['grupo'], 'classe': item['classe'], 'monthly': [0.0] * len(keys),
                      'total': 0.0, 'media': 0.0, 'n_meses': 0, 'somente_detalhe': True}
            known[identity] = target
            bal['despesas'].append(target)
            warnings.append(f"{item['classe']}: pagamento sem conta correspondente no demonstrativo; incluído para revisão.")
        target = known[identity]
        if target.get('somente_detalhe'):
            item['classificacao_pendente'] = True
            target['monthly'][keys.index(item['data'].strftime('%Y-%m'))] += item['valor_pago']
            target['total'] = round(sum(target['monthly']), 2)
            target['media'] = target['total'] / len(keys)
            target['n_meses'] = sum(abs(v) > 0.005 for v in target['monthly'])
    bal['total_despesas_demonstrativos'] = bal['total_despesas']
    bal['total_despesas'] = round(sum(r['total'] for r in bal['despesas']), 2)
    class_totals, group_totals = defaultdict(float), defaultdict(float)
    for item in items:
        class_totals[(item['grupo'], item['classe'])] += item['valor_pago']
        group_totals[item['grupo']] += item['valor_pago']
    first, last = dt.datetime.strptime(keys[0], '%Y-%m').date(), dt.datetime.strptime(keys[-1], '%Y-%m').date()
    last = last.replace(day=calendar.monthrange(last.year, last.month)[1])
    des = {'itens': items, 'classe_totais': dict(class_totals), 'grupo_totais': dict(group_totals),
           'grand_total': round(sum(i['valor_pago'] for i in items), 2), 'periodo': (first, last)}
    for row in bal['despesas']:
        detail = class_totals.get((row['grupo'], row['classe']), 0)
        delta = round(row['total'] - detail, 2)
        if abs(delta) > 0.02:
            warnings.append(f"{row['classe']}: demonstrativo R$ {row['total']:.2f}, pagamentos detalhados R$ {detail:.2f}, diferença R$ {delta:.2f}.")
    # Na combinação com Alma, a cobrança vigente é sempre a desse PDF.
    rec = dict(read_receivables(root / 'alma_rec.pdf'), sistema='alma')
    if (root / 'alma_inad.pdf').exists():
        ina = read_arrears(root / 'alma_inad.pdf')
    else:
        # Ausência declarada no upload misto: não recuperar inad01 do Condo21.
        ina = None
    return {'bal': bal, 'des': des, 'sin': {'grand_total': None}, 'inad': ina,
            'rec': rec, 'divergencias': warnings, 'cobertura': coverage,
            'origem_sistema': 'misto', 'config': config}
