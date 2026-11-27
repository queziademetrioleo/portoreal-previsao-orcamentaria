#!/usr/bin/env python3
# -*- coding: utf-8 -*-
CRITERIOS = """
GERADOR DE PREVISAO ORCAMENTARIA
Uso:  python3 gerar_previsao.py "Sophia I/Sophia I 2026"
      python3 gerar_previsao.py --todos     (processa as 4 pastas 2026)

Le os relatorios do Condominio21 (balanual, desbai06, dessin02, inad01) e gera
"Previsao AUTO - <condominio>.xlsx" replicando a metodologia manual aprendida
dos arquivos Previsao 20XX.xlsx historicos:

REGRAS APRENDIDAS DO HISTORICO (2022-2026, 4 condominios):
 R1. Grupo "Despesas com Obras/Benfeitorias" -> desconsiderado integralmente
     (linha Desconsideracoes do Confronto Inicial).
 R2. Rescisao, Indenizacao Trabalhista e Pensao Alimenticia -> deduzidas 100%
     (eventos pontuais de pessoal; ratio 100% em todos os casos historicos).
 R3. Manutencoes "lumpy" (pintura, portao, eletrica, hidraulica, pequenas
     reformas, cameras, antena, interfone, maquinas, jardim, dedetizacao,
     fossa) -> deduzir a parcela extraordinaria. Calculo: soma dos lancamentos
     do desbai06 classificados como extraordinarios; fallback = fator mediano
     historico de deducao da conta.
 R4. Grupo "Despesas Diversas": seguro tem regra propria; as demais contas ficam
     na propria linha, menos extraordinarios (nao existe provisao).
 R5. DESLIGADA (10/2026): "Despesas Cartoriais e Honorarios" fica na linha propria.
 R6. Contratos, Pro-labore e Taxa de Administracao -> previsao = ultimo valor
     mensal vigente x 12 (anualizacao da tarifa atual, nao a soma historica).
 R7. Aumento previsto: 10% fixo sobre o subtotal (INFLACAO).
 R8. Inadimplencia: nao entra como despesa; reportada como risco de caixa,
     com regua de criticidade > 3 meses da data-base do inad01.
"""
"""
PREVISAO ORCAMENTARIA DE CONDOMINIOS — ferramenta autonoma
Como usar:
    python3 previsao.py
    (o programa pergunta a pasta — arraste a pasta do condominio para o terminal e de Enter)
Ou direto:
    python3 previsao.py "/caminho/da/pasta do condominio"
A pasta deve conter os relatorios exportados do Condominio21:
    balanual.xls  desbai06.xls  [dessin02.xls]  [inad01.xls]  [Previsao XXXX.xlsx]
(entre colchetes = opcionais)
"""
import sys, os, glob, re, datetime, shlex, time
import warnings
warnings.filterwarnings('ignore')
import logging
logger = logging.getLogger('previsao')
import xlrd, openpyxl, unicodedata
from collections import defaultdict
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# ===================== CAMADA DE IA (Anthropic OU OpenAI) =====================
# A IA avalia gastos ambiguos e compras; suas classificacoes alimentam as deducoes
# por lancamento. As regras R1-R8 calculam os valores a partir dessas decisoes.
#
# Provedores suportados (escolha automatica pela chave disponivel):
#   Anthropic: ANTHROPIC_API_KEY ou arquivo chave_claude.txt  (prioridade)
#   OpenAI:    OPENAI_API_KEY    ou arquivo chave_openai.txt
# Forcar provedor: PREVISAO_IA_PROVEDOR=anthropic|openai
# Modelo: PREVISAO_IA_MODELO (default: claude-opus-4-8 / gpt-5.4)
CLAUDE_MODEL = os.environ.get('PREVISAO_IA_MODELO', 'claude-sonnet-4-20250514')
OPENAI_MODEL = os.environ.get('PREVISAO_IA_MODELO_OPENAI',
                              os.environ.get('PREVISAO_IA_MODELO', '') or 'gpt-4.1')
if OPENAI_MODEL.startswith('claude'):
    OPENAI_MODEL = 'gpt-4.1'


def _le_chave_arquivo(nome):
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), nome)
    if os.path.exists(p):
        for line in open(p, encoding='utf-8'):
            line = line.strip()
            if line and not line.startswith('#'):
                return line
    return None


def _claude_key():
    return os.environ.get('ANTHROPIC_API_KEY', '').strip() or _le_chave_arquivo('chave_claude.txt')


def _openai_key():
    return os.environ.get('OPENAI_API_KEY', '').strip() or _le_chave_arquivo('chave_openai.txt')


def _ia_provedor():
    """Retorna 'anthropic', 'openai' ou None (sem chave)."""
    forcado = os.environ.get('PREVISAO_IA_PROVEDOR', '').strip().lower()
    if forcado in ('anthropic', 'openai'):
        return forcado
    if _claude_key():
        return 'anthropic'
    if _openai_key():
        return 'openai'
    return None


def _ia_modelo():
    """Modelo do provedor EFETIVO (considera falhas de billing ja detectadas)."""
    prov = _ia_provedor()
    forcado = os.environ.get('PREVISAO_IA_PROVEDOR', '').strip().lower()
    if prov in _PROVEDOR_FALHOU and forcado not in ('anthropic', 'openai'):
        alt = 'openai' if prov == 'anthropic' else 'anthropic'
        if alt not in _PROVEDOR_FALHOU and (_openai_key() if alt == 'openai' else _claude_key()):
            prov = alt
    return CLAUDE_MODEL if prov == 'anthropic' else OPENAI_MODEL


def _ia_disponivel():
    return _ia_provedor() is not None

def _anthropic_chat(system, user, max_tokens, temperature=None):
    """POST /v1/messages da Anthropic (sem SDK). Retorna texto ou levanta excecao."""
    import json as _json, urllib.request
    body = {'model': CLAUDE_MODEL, 'max_tokens': max_tokens,
            'system': system,
            'messages': [{'role': 'user', 'content': user}]}
    if temperature is not None:
        body['temperature'] = temperature
    req = urllib.request.Request(
        'https://api.anthropic.com/v1/messages',
        data=_json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json',
                 'x-api-key': _claude_key(),
                 'anthropic-version': '2023-06-01'})
    with urllib.request.urlopen(req, timeout=300) as r:
        data = _json.loads(r.read().decode('utf-8'))
    if not isinstance(data, dict):
        raise RuntimeError('Anthropic retornou JSON inválido')
    return ''.join(b.get('text', '') for b in data.get('content', [])
                   if isinstance(b, dict) and b.get('type') == 'text')


def _openai_reasoning_effort():
    """Raciocinio configuravel para modelos compativeis; Sol usa high por padrao."""
    if not OPENAI_MODEL.startswith(('gpt-5', 'gpt-6', 'o1', 'o3', 'o4')):
        return None
    effort = os.environ.get('PREVISAO_IA_REASONING_EFFORT', 'high').strip().lower() or 'high'
    if effort not in ('low', 'medium', 'high', 'xhigh', 'max'):
        raise ValueError('PREVISAO_IA_REASONING_EFFORT deve ser low, medium, high, xhigh ou max')
    return effort


def _openai_chat(system, user, max_tokens, temperature=None):
    """POST /v1/chat/completions da OpenAI (sem SDK). Retorna texto ou levanta excecao."""
    import json as _json, urllib.request
    body = {'model': OPENAI_MODEL,
            'max_completion_tokens': max_tokens,
            'messages': [{'role': 'system', 'content': system},
                         {'role': 'user', 'content': user}]}
    effort = _openai_reasoning_effort()
    if effort:
        body['reasoning_effort'] = effort
        # max_completion_tokens inclui raciocinio e resposta visivel.
        body['max_completion_tokens'] = max_tokens + 16384
    elif temperature is not None:
        body['temperature'] = temperature
    req = urllib.request.Request(
        'https://api.openai.com/v1/chat/completions',
        data=_json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json',
                 'Authorization': f'Bearer {_openai_key()}'})
    with urllib.request.urlopen(req, timeout=300) as r:
        data = _json.loads(r.read().decode('utf-8'))
    choice = data['choices'][0]
    if choice.get('finish_reason') == 'length':
        raise RuntimeError('OpenAI atingiu o limite de tokens; resposta incompleta')
    content = choice['message'].get('content')
    if not content:
        raise RuntimeError('OpenAI retornou resposta vazia')
    usage = data.get('usage', {})
    logger.info('OpenAI: modelo=%s raciocinio=%s entrada=%s saida=%s',
                OPENAI_MODEL, effort or 'padrao',
                usage.get('prompt_tokens'), usage.get('completion_tokens'))
    return content


_PROVEDOR_FALHOU = set()   # provedores que falharam nesta execucao (ex.: sem credito)


def _claude_chat(system, user, max_tokens=4000, temperature=None):
    """Chat com o provedor de IA ativo (Anthropic ou OpenAI). Retorna texto ou None.
    Nome mantido por compatibilidade — roteia conforme _ia_provedor().
    Provedor explicito nao troca de fornecedor. Em selecao automatica, usa fallback."""
    prov = _ia_provedor()
    if prov is None:
        return None
    forcado = os.environ.get('PREVISAO_IA_PROVEDOR', '').strip().lower()
    ordem = ([prov] if forcado in ('anthropic', 'openai') else
             [prov] + [p for p in ('anthropic', 'openai') if p != prov])
    for p in ordem:
        if p in _PROVEDOR_FALHOU:
            continue
        if p == 'anthropic' and not _claude_key():
            continue
        if p == 'openai' and not _openai_key():
            continue
        try:
            fn = _openai_chat if p == 'openai' else _anthropic_chat
            return fn(system, user, max_tokens, temperature)
        except Exception as e:
            _PROVEDOR_FALHOU.add(p)
            logger.warning('IA %s falhou (%s: %s)', p, type(e).__name__, e)
    logger.warning('Nenhum provedor de IA disponivel — seguindo so com as regras.')
    return None

def _extrai_json(texto):
    """Extrai objeto JSON da resposta (tolera cercas ```json ... ```)."""
    import json as _json
    t = texto.strip()
    if t.startswith('```'):
        t = re.sub(r'^```[a-zA-Z]*\s*', '', t)
        t = re.sub(r'\s*```$', '', t)
    ini, fim = t.find('{'), t.rfind('}')
    if ini >= 0 and fim > ini:
        t = t[ini:fim + 1]
    return _json.loads(t)

def _recupera_itens_json(texto):
    """Recupera objetos {id,sugestao,justificativa} de um JSON truncado/malformado.
    Varre o texto por objetos individuais bem-formados, ignorando o que quebrou."""
    import json as _json
    itens = []
    for m in re.finditer(r'\{[^{}]*?"id"\s*:\s*\d+[^{}]*?\}', texto):
        try:
            itens.append(_json.loads(m.group(0)))
        except Exception:
            continue
    return itens

IA_SISTEMA_CLASSIF = """\
Voce e um analista financeiro de condominios no Brasil especializado em previsao orcamentaria.

TAREFA: Para cada lancamento, classificar como:
- "Recorrente": mantem na base — despesa periodica/recorrente do condominio
- "Extraordinaria": remove da base — evento pontual claro, nao se repetira
- "Revisar": ambiguo, impossivel decidir sem contexto humano

REGRA PRINCIPAL — AVALIE CADA CASO:
Atue como um avaliador financeiro, e nao como um classificador por palavra-chave.
Para cada lancamento, monte mentalmente um pequeno caso: o que foi comprado, qual a
finalidade no condominio, se e consumo ou reposicao, se existe periodicidade observada
e se seria razoavel comprar esse mesmo item novamente no proximo ano.

EXTRAORDINARIA (evidencia inequivoca):
- Empresa de pintura/reforma contratada para projeto especifico com NFs em serie ou "Sinal"/"Parcela X/Y"/"Restante"
- Compra de EQUIPAMENTO NOVO identificavel pelo nome: amplificador, camera completa, motor de portao, bomba nova, placa de ramais, central nova
- Parcelas de grande reparo documentado (ex: "Reparo PC de energia blocos A e B parcela X/Y")
- Material de obra em volume claramente acima do normal (argamassa, pastilhas, estrutural)
- Rescisao trabalhista, indenizacao, processo judicial

RECORRENTE (manter na base quando ha contexto de operacao periodica):
- materiais de consumo e reposicoes claramente periodicas (limpeza, expediente,
  pequenas compras operacionais)
- Material de pintura usado em manutencao preventiva periodica; se vinculado a uma obra pontual, avaliar como extraordinario
- Visitas mensais/periodicas de qualquer tipo de manutencao
- Compras de insumos eletricos, hidraulicos e de seguranca cujo consumo/reposicao periodica esteja sustentado pelo contexto
- Revisoes periodicas (trimestral, semestral, anual) de qualquer sistema

PERGUNTA OBRIGATORIA PARA AQUISICOES:
Antes de classificar, responda mentalmente, nesta ordem:
1. "Isso e consumo/reposicao que se repete ou uma aquisicao pontual?"
2. "Ha evidencia de que esse condominio compra isso todo ano ou periodicamente?"
3. "Se eu estivesse montando a previsao do proximo ano, eu colocaria esse gasto na
   base ordinaria ou o retiraria por ser um evento excepcional?"
Se a resposta indicar compra pontual, classifique EXTRAORDINARIA; se indicar consumo
ou reposicao periodica, classifique RECORRENTE. Nao use uma palavra isolada como prova:
avalie o significado completo da descricao, o valor, a frequencia e o contexto.
REVISAR fica reservado para casos em que, mesmo apos essas perguntas, nao houver
evidencia suficiente para decidir.
O historico fornecido cobre apenas o periodo observado: nao invente compras em anos
anteriores. Meses com gasto na classe NAO significam meses com compra do mesmo item.
Parcelas de uma unica aquisicao NAO provam recorrencia. A falta de correspondencia
com o demonstrativo e uma questao de conciliacao, nao prova de ambiguidade do gasto.
Valor baixo NAO prova recorrencia. Nao presuma reposicao rotineira apenas porque o
objeto custa pouco, pertence a manutencao ou porque a conta tem outros pagamentos.
Para bens duraveis e melhorias, avalie a expectativa de nova compra no proximo ano:
sem indicio de consumo ou reposicao periodica, uma aquisicao identificada como
pontual deve ser EXTRAORDINARIA. Nao invente quebra, reparo ou reposicao se a
descricao nao informa isso. Uma manutencao anual pode ser RECORRENTE mesmo com
apenas um pagamento; a natureza e a finalidade prevalecem sobre a contagem.
Possibilidade de quebrar, desgastar ou precisar de troca algum dia NAO implica
compra anual. Um bem duravel adquirido para instalar ou melhorar uma area nao deve
entrar automaticamente na base do proximo ano. Para afirmar reposicao periodica,
aponte um fato concreto da descricao ou do historico; nao use suposicoes como
"frequentemente substituido em areas comuns" sem evidencia. Compare o caso com
consumo de insumos e servicos periodicos versus aquisicao de um bem que permanece
em uso por varios anos. Nao confunda despesa de manutencao pontual com contrato
ou rotina de manutencao periodica.
Na justificativa, apresente o caso resumido: natureza do gasto, evidencia observada
e expectativa de repeticao no proximo ano. Use ate 60 palavras, sem expor raciocinio interno.

CALIBRACAO:
Se houver valores de referencia do calculo manual do especialista, use-os para calibrar.
Quando uma classe tem muitos itens e o total de "Extraordinaria" que voce calcularia excederia
significativamente o que o especialista historicamente remove, seja mais conservador e
reclassifique itens ambiguos para "Recorrente".

Responda APENAS JSON: {"itens": [{"id": <numero>, "sugestao": "Recorrente|Extraordinaria|Revisar", "justificativa": "caso resumido em ate 60 palavras"}]}
"""

def ia_classificar_revisar(itens, nome_condo, manual=None):
    """Avalia itens ambiguos e compras. Retorna {indice: (categoria, justificativa)}.
    manual: resultado de parse_previsao() — usado como referencia de calibracao."""
    import json
    rev = [(i, it) for i, it in enumerate(itens)
           if it['cat'] == 'Revisar' or
           (it['cat'] == 'Recorrente' and re.search(
               r'\b(aquisicao|compra|compras)\b', _norm(it.get('descricao'))))]
    if not rev:
        return {}
    if not _ia_disponivel():
        logger.warning('Avaliador sem IA disponivel: %d lancamentos nao avaliados.', len(rev))
        return {}
    logger.info('🤖 IA avaliando %d lancamentos (%s)...', len(rev), _ia_modelo())

    def registro(it):
        return {'data': str(it.get('data') or ''),
                'valor': it['valor_pago'], 'descricao': it.get('descricao') or '',
                'sistema': it.get('sistema') or 'condo21'}

    historico = defaultdict(list)
    for it in itens:
        historico[(_norm(it.get('grupo')), _norm(it.get('classe')))].append(registro(it))

    # Contexto de referencia: valores de cada classe no calculo manual do especialista
    ref_ctx = ''
    if manual and manual.get('contas'):
        linhas_ref = [ct for ct in manual['contas'] if ct['base'] and abs(ct['base']) > 0.5]
        if linhas_ref:
            ref_ctx = ('\n\nREFERENCIA DO ESPECIALISTA (calculo manual aprovado para este condominio):\n'
                       'Estes sao os valores finais que o especialista definiu para cada classe '
                       '(base = total do periodo, ajuste = reducao aplicada pelo especialista):\n')
            for ct in linhas_ref[:30]:
                ajuste_str = f'  ajuste={ct["ajuste"]:,.2f}' if ct['ajuste'] is not None else ''
                ref_ctx += f'  {ct["nome"]}: base={ct["base"]:,.2f}{ajuste_str}\n'
            ref_ctx += ('Use esses valores como calibracao: se sua soma de "Extraordinaria" '
                        'para uma classe exceder o ajuste do especialista, seja mais conservador '
                        'e reclassifique itens ambiguos para "Recorrente".\n')

    out = {}
    LOTE = 25  # lotes menores -> menos risco de truncar o JSON da resposta
    n_lotes = (len(rev) + LOTE - 1) // LOTE
    for nlote, k in enumerate(range(0, len(rev), LOTE), 1):
        lote = rev[k:k + LOTE]
        lancamentos = [dict(registro(it), id=j, grupo=it['grupo'], classe=it['classe'],
                            meses_com_gasto_na_classe=it.get('n_meses'),
                            sem_correspondencia_demonstrativo=bool(it.get('classificacao_pendente')))
                       for j, (i, it) in enumerate(lote)]
        classes = {(_norm(it['grupo']), _norm(it['classe'])) for i, it in lote}
        contexto = [{'grupo': g, 'classe': c, 'lancamentos': historico[(g, c)]}
                    for g, c in sorted(classes)]
        prompt = (f'Condominio: {nome_condo}{ref_ctx}\n\n'
                  'Avalie somente os IDs em lancamentos_a_avaliar. O historico inclui '
                  'todos os pagamentos das respectivas contas, inclusive outros lotes.\n' +
                  json.dumps({'lancamentos_a_avaliar': lancamentos,
                              'historico_das_contas': contexto}, ensure_ascii=False))
        # Cada lote e independente: ate 3 tentativas; NUNCA aborta os demais lotes.
        respostas_lote = {}
        for tentativa in range(3):
            faltantes = sorted(set(range(len(lote))) - set(respostas_lote))
            pedido = prompt + f'\nResponda todos estes IDs ainda sem avaliacao: {faltantes}.'
            resp = _claude_chat(IA_SISTEMA_CLASSIF, pedido, max_tokens=8000)
            if not resp:
                continue
            try:
                dados_lote = _extrai_json(resp)
                itens_lote = dados_lote.get('itens', []) if isinstance(dados_lote, dict) else []
            except Exception:
                itens_lote = _recupera_itens_json(resp)  # JSON truncado -> recupera o que der
            for d in itens_lote if isinstance(itens_lote, list) else []:
                if not isinstance(d, dict):
                    continue
                try:
                    j = int(d.get('id', -1))
                except (ValueError, TypeError):
                    continue
                if (j in faltantes and str(d.get('sugestao', '')).strip().capitalize()
                        in ('Recorrente', 'Extraordinaria', 'Revisar')):
                    respostas_lote[j] = d
            if len(respostas_lote) == len(lote):
                break
        logger.info('Lote %d/%d: %d/%d avaliacoes recebidas',
                    nlote, n_lotes, len(respostas_lote), len(lote))
        if len(respostas_lote) < len(lote):
            logger.warning('Lote %d/%d: %d lancamentos sem avaliacao apos 3 tentativas.',
                           nlote, n_lotes, len(lote) - len(respostas_lote))
        for d in respostas_lote.values():
            try:
                j = int(d.get('id', -1))
            except (ValueError, TypeError):
                continue
            if 0 <= j < len(lote):
                idx = lote[j][0]
                sug = str(d.get('sugestao', '')).strip().capitalize()
                if sug not in ('Recorrente', 'Extraordinaria', 'Revisar'):
                    sug = 'Revisar'
                out[idx] = (sug, str(d.get('justificativa', ''))[:600])
    return out


def aplicar_avaliacoes_ia(itens, sugestoes):
    """Aplica a natureza do gasto sem apagar alertas de conciliacao documental."""
    aplicadas = 0
    for idx, (categoria, justificativa) in sugestoes.items():
        it = itens[idx]
        if categoria in ('Extraordinaria', 'Recorrente', 'Revisar'):
            it['cat'] = categoria
            it['motivo'] = f'IA: {justificativa}'
            aplicadas += categoria != 'Revisar'
    logger.info('Avaliador: %d respostas, %d decisoes aplicadas, %d gastos ainda em revisao',
                len(sugestoes), aplicadas, sum(it['cat'] == 'Revisar' for it in itens))
    return aplicadas

def ia_parecer(R, nome_condo):
    """Parecer executivo escrito pela IA a partir dos numeros calculados."""
    if not _ia_disponivel():
        return None
    logger.info('🤖 IA escrevendo parecer executivo...')
    ex_top = defaultdict(float)
    for it in R['des']['itens']:
        if it['cat'] == 'Extraordinaria':
            ex_top[f"{it['grupo']} > {it['classe']}"] += it['valor_pago']
    ex_txt = '\n'.join(f'  - {k}: R${v:,.2f}' for k, v in
                       sorted(ex_top.items(), key=lambda x: -x[1])[:8])
    inad_txt = 'sem inadimplencia registrada'
    if R['inad']:
        criterio = _criterio_2_meses(R['inad']) or 'critica (>=3 meses)'
        inad_txt = (f"total R${R['inad']['total']:,.2f}; {criterio} "
                    f"R${R['inad']['critica']:,.2f} ({R['inad']['unidades_criticas']} unidade(s)); "
                    f"impacto mensal na receita R${R['inad']['impacto_mensal_receita']:,.2f}")
    man_txt = 'sem previsao manual para comparar'
    if R['manual']:
        cf = R['manual']['confronto']
        man = cf.get('subtotal atual') or cf.get('subtotal inicial') or 0
        if man:
            man_txt = f"subtotal manual R${man:,.2f} vs automatico R${R['subtotal']:,.2f}"
    bal = R['bal']
    resumo = (
        f"Condominio: {nome_condo}\n"
        f"Despesa total 12 meses: R${R['base_total']:,.2f}\n"
        f"Receita total 12 meses: R${bal['total_receitas'] or 0:,.2f}\n"
        f"Saldo inicial: R${bal['saldo_inicial'] or 0:,.2f} | final: R${bal['saldo_final'] or 0:,.2f}\n"
        f"Desconsideracoes (obras): R${R['desconsideracoes']:,.2f}\n"
        f"Base recorrente ajustada (subtotal): R${R['subtotal']:,.2f}\n"
        f"Previsao anual (+{float(R.get('inflacao_pct') or INFLACAO):.0%}): R${R['total_previsto']:,.2f} "
        f"(mensal R${R['total_previsto']/12:,.2f})\n"
        f"Receita mensal media atual: R${(bal['total_receitas'] or 0)/12:,.2f}\n"
        f"Principais despesas extraordinarias removidas:\n{ex_txt or '  (nenhuma)'}\n"
        f"Inadimplencia: {inad_txt}\n"
        f"Comparacao com previsao manual: {man_txt}\n")
    return _claude_chat(
        'Voce e um consultor financeiro de condominios. Escreva um PARECER EXECUTIVO '
        'em portugues do Brasil (350-500 palavras), claro para sindicos leigos, sobre a '
        'previsao orcamentaria a seguir. Estruture em: 1) Situacao atual; 2) O que foi '
        'ajustado e por que; 3) Riscos (inadimplencia, deficit, despesas volateis); '
        '4) Recomendacoes praticas (taxa condominial, fundo de reserva). '
        'Use os numeros fornecidos; nao invente valores. Responda apenas com o texto '
        'do parecer, sem markdown.',
        resumo, max_tokens=2000)


# ----------------------------------------------------------------------------
def _xldate(wb, v):
    try:
        return datetime.datetime(*xlrd.xldate_as_tuple(v, wb.datemode)).date()
    except Exception:
        return None

def _num(v):
    if isinstance(v, (int, float)):
        return float(v)
    if v is None:
        return 0.0
    # Trata formato brasileiro: 1.234,56 → 1234.56 e 1.234 → 1234
    s = str(v).strip().replace('.', '').replace(',', '.')
    try:
        return float(s)
    except Exception:
        return 0.0

def _norm(s):
    s = str(s or '').lower().strip()
    s = ''.join(c for c in unicodedata.normalize('NFD', s) if unicodedata.category(c) != 'Mn')
    return s

# ----------------------------------------------------------------------------
# DESBAI06 - analitico de despesas baixadas (base principal de classificacao)
# ----------------------------------------------------------------------------
def parse_desbai(path):
    wb = xlrd.open_workbook(path)
    sh = wb.sheet_by_index(0)
    # localizar linha de cabecalho ("Classe da Conta")
    start = None
    for r in range(sh.nrows):
        if 'classe da conta' in _norm(sh.cell_value(r, 2)):
            start = r + 1
            break
    if start is None:
        start = 22
    itens = []
    classe_totais = {}   # (grupo,classe) -> total relatorio
    grupo_totais = {}
    grand_total = None
    cur_grupo = None
    cur_classe = None
    next_is_group = True
    for r in range(start, sh.nrows):
        c0 = str(sh.cell_value(r, 0)).strip()
        c4 = sh.cell_value(r, 4)
        c6 = str(sh.cell_value(r, 6)).strip()
        c7 = sh.cell_value(r, 7)
        c8 = sh.cell_value(r, 8)
        c9 = str(sh.cell_value(r, 9)).strip()
        # totais
        n6 = _norm(c6)
        if n6.startswith('total classe'):
            classe_totais[(cur_grupo, cur_classe)] = _num(c7)
            continue
        if n6.startswith('total grupo'):
            grupo_totais[cur_grupo] = _num(c7)
            next_is_group = True
            continue
        if n6.startswith('total condominio') or n6 == 'total:':
            grand_total = _num(c7)
            continue
        # item (tem data de pagamento em col4)
        if isinstance(c4, float) and c4 > 30000:
            forn = c0.lstrip('.').strip()
            itens.append({
                'grupo': cur_grupo, 'classe': cur_classe,
                'fornecedor': forn,
                'data': _xldate(wb, c4),
                'tipo_pgto': str(sh.cell_value(r, 5)).strip(),
                'valor_lcto': _num(c7),
                'valor_pago': _num(c8) if _num(c8) else _num(c7),
                'descricao': c9 or forn,
            })
            continue
        # linha estrutural (texto em col0, sem data)
        if c0 and not c0.lower().startswith('cond.'):
            if next_is_group:
                cur_grupo = c0
                next_is_group = False
                cur_classe = None
            else:
                cur_classe = c0
        # se for a linha entidade "COND. ..." apenas ignora (mantem next_is_group)
    return {'itens': itens, 'classe_totais': classe_totais,
            'grupo_totais': grupo_totais, 'grand_total': grand_total,
            'periodo': (min((i['data'] for i in itens if i['data']), default=None),
                        max((i['data'] for i in itens if i['data']), default=None))}

# ----------------------------------------------------------------------------
# BALANUAL - demonstrativo mensal de receitas e despesas
# ----------------------------------------------------------------------------
def parse_balanual(path):
    wb = xlrd.open_workbook(path)
    sh = wb.sheet_by_index(0)
    def rownorm(r):
        return [_norm(sh.cell_value(r, c)) for c in range(sh.ncols)]
    # localizar diretamente os cabecalhos das secoes (col2 = Receitas/Despesas + meses)
    sec_rec = sec_desp = None
    saldo_ini = saldo_fim = None
    for r in range(sh.nrows):
        c2 = _norm(sh.cell_value(r, 2))
        has_month = any(re.match(r'\d{2}/\d{4}', str(sh.cell_value(r, c)).strip()) for c in range(sh.ncols))
        if not has_month:
            continue
        if c2 == 'receitas' and sec_rec is None:
            sec_rec = r
        elif c2 == 'despesas' and sec_desp is None:
            sec_desp = r
    def parse_section(head):
        if head is None:
            return [], None, [], []
        # colunas de meses = colunas entre col4 e a col 'total'
        total_col = None
        media_col = None
        month_cols = []
        for c in range(sh.ncols):
            v = _norm(sh.cell_value(head, c))
            if v == 'total':
                total_col = c
            elif v == 'media':
                media_col = c
            elif re.match(r'\d{2}/\d{4}', str(sh.cell_value(head, c)).strip()):
                month_cols.append(c)
        mlabels = [str(sh.cell_value(head, c)).strip() for c in month_cols]
        nmcols = max(len(month_cols), 1)
        linhas = []
        cur_grp = None
        total_geral = None
        r = head + 1
        while r < sh.nrows:
            c0 = str(sh.cell_value(r, 0)).strip()
            c3 = _norm(sh.cell_value(r, 3))
            monthly = [_num(sh.cell_value(r, c)) for c in month_cols]
            tot = _num(sh.cell_value(r, total_col)) if total_col is not None else sum(monthly)
            # fim da secao
            if c3 == 'total:':
                total_geral = tot if total_col is not None else sum(monthly)
                break
            if 'demonstrativo' in _norm(c0):
                break
            has_month_vals = any(abs(x) > 0.005 for x in monthly)
            if c0 and not has_month_vals and abs(tot) < 0.005:
                cur_grp = c0  # cabecalho de grupo
            elif c0 and (has_month_vals or abs(tot) > 0.005):
                nmonths = sum(1 for x in monthly if abs(x) > 0.005)
                media = _num(sh.cell_value(r, media_col)) if media_col is not None else tot / nmcols
                linhas.append({'grupo': cur_grp, 'classe': c0,
                               'monthly': monthly, 'total': tot,
                               'media': media, 'n_meses': nmonths})
            r += 1
        return linhas, total_geral, mlabels, month_cols
    receitas, tot_rec, mlabels, _ = parse_section(sec_rec) if sec_rec is not None else ([], None, [], [])
    despesas, tot_desp, _, _ = parse_section(sec_desp) if sec_desp is not None else ([], None, [], [])
    # saldos
    for r in range(sh.nrows):
        rn = ' '.join(rownorm(r))
        if 'saldos iniciais' in rn:
            # valores na proxima linha (col4 = primeiro mes)
            for rr in range(r, min(r+3, sh.nrows)):
                vals = [sh.cell_value(rr, c) for c in range(4, sh.ncols) if isinstance(sh.cell_value(rr, c), float)]
                if vals:
                    saldo_ini = vals[0]
                    break
        if 'saldos finais' in rn:
            for rr in range(r, min(r+3, sh.nrows)):
                vals = [sh.cell_value(rr, c) for c in range(4, sh.ncols) if isinstance(sh.cell_value(rr, c), float)]
                if vals:
                    saldo_fim = vals[-1]
                    break
    if not mlabels and despesas:
        # se receitas falhou, derivar meses da secao de despesas
        mlabels = [f'M{i+1}' for i in range(len(despesas[0]['monthly']))]
    if not mlabels or not despesas:
        raise ValueError('O balancete não tem a estrutura esperada do Condo21. Se os relatórios são da Group, selecione Group e envie as exportações XLSX originais.')
    return {'receitas': receitas, 'despesas': despesas,
            'total_receitas': tot_rec, 'total_despesas': tot_desp,
            'saldo_inicial': saldo_ini, 'saldo_final': saldo_fim,
            'meses': mlabels, 'n_meses': len(mlabels)}

# ----------------------------------------------------------------------------
# DESSIN02 - sintetico de despesas (cross-check)
# ----------------------------------------------------------------------------
def parse_dessin(path):
    wb = xlrd.open_workbook(path)
    sh = wb.sheet_by_index(0)
    grand = None
    for r in range(sh.nrows):
        rn = [_norm(sh.cell_value(r, c)) for c in range(sh.ncols)]
        if any(x.startswith('total geral') for x in rn):
            nums = [_num(sh.cell_value(r, cc)) for cc in range(sh.ncols)]
            grand = max(nums)
    if grand is None:  # fallback: maior "Total:" da planilha
        best = 0.0
        for r in range(sh.nrows):
            rn = [_norm(sh.cell_value(r, c)) for c in range(sh.ncols)]
            if any(x == 'total:' for x in rn):
                best = max(best, max(_num(sh.cell_value(r, cc)) for cc in range(sh.ncols)))
        grand = best or None
    return {'grand_total': grand}

# ----------------------------------------------------------------------------
# INAD01 - inadimplencia
# ----------------------------------------------------------------------------
# Inadimplente = boleto em aberto nos três meses anteriores ao relatório (José, 10/2026; 3 meses desde 17/11/2026).
REGRAS_INAD_2_MESES = ('misto_ultimos_2_meses_alma', 'group_ultimos_2_meses')


def _criterio_2_meses(inad):
    return {'misto_ultimos_2_meses_alma': 'três meses anteriores ao relatório Alma',
            'group_ultimos_2_meses': 'três meses anteriores ao relatório Group'}.get(inad.get('regra'))



def _media_ultimos_3_meses(monthly):
    """R6: parcela mensal vigente do contrato (nome mantido por compatibilidade).

    Parcela = último pagamento do balancete ÷ nº de meses que ele cobre (o próprio
    mês + os meses sem pagamento logo antes). Pega o reajuste mais recente (Prainha:
    Taxa de Administração 2.875 → 3.070 em out) e a parcela atrasada paga em dobro
    (Contrato Serasa: set = 0, out = 230,48 → 115,24) — José Henrique 05/11/2026.
    Meses vazios depois do último pagamento (mês ainda não fechado) ficam fora."""
    vals = list(monthly or [])
    while vals and abs(vals[-1]) <= 0.005:
        vals.pop()
    if not vals:
        return 0.0
    meses = 1
    while meses < len(vals) and abs(vals[-1 - meses]) <= 0.005:
        meses += 1
    if meses == len(vals):  # só um pagamento no ano: não dá p/ saber quantos meses cobre
        meses = 1
    return vals[-1] / meses


def _eh_r6(classe):
    nc = _norm(classe or '')
    return any(k in nc for k in ANUALIZAR) and '13' not in nc


def _parcelas_r6(despesas):
    """R6 por classe, não por linha (José 06/11/2026, Cidade de Cabo Frio).

    Se a mesma conta anualizada (contrato, pró-labore, taxa de administração) cai em
    mais de uma linha — sistemas diferentes que escrevem o grupo de outro jeito —, a
    parcela vigente sai da soma mês a mês das linhas e fica na linha com o pagamento
    mais recente; as demais ficam com zero. Sem isso cada linha virava parcela × 12 e
    a conta saía dobrada (pró-labore 3.242 em vez de 1.621).
    Devolve ({índice da linha: parcela mensal}, {índice: observação}, [alertas])."""
    por_classe = defaultdict(list)
    for i, l in enumerate(despesas):
        if _eh_r6(l['classe']):
            por_classe[_norm(l['classe'])].append(i)
    parcelas, notas, alertas = {}, {}, []
    for idx in por_classe.values():
        n = max(len(despesas[i]['monthly'] or []) for i in idx)
        soma = [sum((despesas[i]['monthly'] or [])[k] if k < len(despesas[i]['monthly'] or []) else 0.0
                    for i in idx) for k in range(n)]

        def ultimo(serie):
            return max((k for k, v in enumerate(serie or []) if abs(v) > 0.005), default=-1)
        dono = max(idx, key=lambda i: (ultimo(despesas[i]['monthly']), -i))
        parcelas[dono] = _media_ultimos_3_meses(soma)
        for i in idx:
            if i != dono:
                parcelas[i] = 0.0
                notas[i] = f'somada à linha "{despesas[dono]["grupo"]}"'
        if len(idx) > 1:
            alertas.append(f'{despesas[dono]["classe"]}: aparece em {len(idx)} grupos '
                           f'({", ".join(despesas[i]["grupo"] or "sem grupo" for i in idx)}); '
                           'a parcela foi calculada uma vez só, na linha com o pagamento mais recente.')
    return parcelas, notas, alertas


def _mes_tuple(m):
    try:
        mm, aa = (int(x) for x in str(m).split('/'))
        return (aa, mm)
    except ValueError:
        return None


def _eh_taxa_condominio_condo21(classe):
    """Classe de taxa condominial no INAD01 do Condo21. Complemento fica fora (R8)."""
    nc = _norm(classe or '')
    return 'condom' in nc and ('taxa' in nc or 'tx' in nc) and 'compl' not in nc


def _unidades_criticas_condo21(unidade_meses, unidade_itens, data_base):
    """R8 Condo21: unidade crítica = 3+ meses seguidos em aberto, sendo a sequência
    atual — o último mês devido é um dos dois meses anteriores ao relatório (ou o
    próprio mês). Dívida antiga com os meses recentes pagos é acordo e não entra
    (José 04/11/2026, Prainha 4-201: devia até 04/2025 e paga desde 05/2025).
    Impacto: a taxa da unidade de um mês."""
    limite = None
    if data_base:
        a, m = data_base.year, data_base.month - 2
        if m <= 0:
            a, m = a - 1, m + 12
        limite = (a, m)
    criticas = {}
    for u, meses_str in unidade_meses.items():
        meses = sorted({t for t in map(_mes_tuple, meses_str) if t})
        if not meses or (limite and meses[-1] < limite):
            continue
        consec = 1  # sequência que termina no último mês devido
        for k in range(len(meses) - 1, 0, -1):
            (pa, pm), (ca, cm) = meses[k - 1], meses[k]
            if (ca, cm) == ((pa, pm + 1) if pm < 12 else (pa + 1, 1)):
                consec += 1
            else:
                break
        if consec < 3:
            continue
        tx_items = [i for i in unidade_itens[u] if _eh_taxa_condominio_condo21(i.get('classe'))]
        base = tx_items or unidade_itens[u]
        tx_media = sum(i['valor'] for i in base) / len(base)
        criticas[u] = {'meses_consecutivos': consec, 'tx_mensal_media': tx_media,
                       'impacto': tx_media}  # abate apenas 1 mês da receita
    return criticas

def parse_inad(path):
    wb = xlrd.open_workbook(path)
    sh = wb.sheet_by_index(0)
    data_base = None
    for r in range(sh.nrows):
        t = str(sh.cell_value(r, 0))
        m = re.search(r'até\s+(\d{2}/\d{2}/\d{4})', t) or re.search(r'ate\s+(\d{2}/\d{2}/\d{4})', _norm(t))
        if m:
            try:
                data_base = datetime.datetime.strptime(m.group(1), '%d/%m/%Y').date()
            except Exception:
                pass
        if data_base:
            break
    itens = []
    cur_unidade = None
    total = None
    # achar header
    start = 0
    for r in range(sh.nrows):
        if 'mes ref' in _norm(sh.cell_value(r, 4)) or 'vencimento' in _norm(sh.cell_value(r, 5)):
            start = r + 1
            break
    for r in range(start, sh.nrows):
        c0 = str(sh.cell_value(r, 0)).strip()
        c1 = str(sh.cell_value(r, 1)).strip()
        c4 = str(sh.cell_value(r, 4)).strip()
        c5 = sh.cell_value(r, 5)
        c6 = sh.cell_value(r, 6)
        c10 = sh.cell_value(r, 10)
        n5 = _norm(sh.cell_value(r, 5))
        # codigo da unidade isolado na col1 (ex.: "B-402")
        if c1 and not c0 and c4 == '' and not isinstance(c5, float):
            cur_unidade = c1
            continue
        # nome do devedor: "301 - NOME" ou "402 B - FERNANDO ROBERTO TORRE"
        m = re.match(r'^(.+?)\s*-\s*(.+)$', c0)
        if m and c4 == '' and not isinstance(c5, float) and not _norm(c0).startswith('total'):
            # anexa o nome ao codigo ja detectado, sem duplicar (ex.: "203 - NOME" ja contem "203")
            if cur_unidade and '—' not in cur_unidade and not c0.startswith(cur_unidade):
                cur_unidade = f'{cur_unidade} — {c0}'
            else:
                cur_unidade = c0
            continue
        if n5.startswith('total') and 'total' in n5:
            if "total:" == n5 or n5 == 'total:':
                total = _num(c6)
            continue
        # item: tem mes ref (MM/AAAA) e vencimento serial
        if re.match(r'\d{2}/\d{4}', c4) and isinstance(c5, float) and c5 > 30000:
            venc = _xldate(wb, c5)
            valor = _num(c6)
            proj = _num(c10)
            meses_atraso = None
            if data_base and venc:
                meses_atraso = (data_base.year - venc.year) * 12 + (data_base.month - venc.month)
            itens.append({'unidade': cur_unidade, 'classe': c0.replace('³', '').strip(),
                          'mes_ref': c4, 'vencimento': venc, 'valor': valor,
                          'proj_rec': proj, 'meses_atraso': meses_atraso})
    if total is None:
        total = sum(i['valor'] for i in itens)
    return {'data_base': data_base, 'itens': itens, 'total': total}

# ----------------------------------------------------------------------------
# PREVISAO xlsx (manual)
# ----------------------------------------------------------------------------
def parse_previsao(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = None
    for name in wb.sheetnames:
        if 'contas' in _norm(name):
            ws = wb[name]
            break
    if ws is None:
        ws = wb[wb.sheetnames[0]]
    contas = []
    confronto = {}
    for r in range(1, ws.max_row + 1):
        c1 = ws.cell(r, 1).value
        c2 = ws.cell(r, 2).value
        c3 = ws.cell(r, 3).value
        c4 = ws.cell(r, 4).value
        c5 = ws.cell(r, 5).value
        n3 = _norm(c3)
        if n3 in ('valor transportado', 'desconsiderações', 'desconsideracoes', 'subtotal inicial', 'subtotal atual'):
            confronto[n3] = _num(c4)
        code = str(c2).strip() if c2 is not None else ''
        if re.match(r'^\d{2}\.\d{2}$', code):
            contas.append({'codigo': code, 'nome': str(c3).strip() if c3 else '',
                           'base': _num(c4), 'ajuste': (None if c5 is None else _num(c5))})

    previsao = []
    ws_prev = None
    for name in wb.sheetnames:
        nn = _norm(name).replace(' ', '')
        if 'previs' in nn and '(2)' not in name:
            ws_prev = wb[name]
            break
    if ws_prev is not None:
        for r in range(9, 56):
            label = ws_prev.cell(r, 3).value
            anual = ws_prev.cell(r, 4).value
            rateio = ws_prev.cell(r, 5).value
            mensal = ws_prev.cell(r, 6).value
            if label is None and anual is None and rateio is None and mensal is None:
                continue
            previsao.append({
                'row': r,
                'label': str(label).strip() if label is not None else None,
                'anual': float(anual) if isinstance(anual, (int, float)) else anual,
                'rateio': float(rateio) if isinstance(rateio, (int, float)) else rateio,
                'mensal': float(mensal) if isinstance(mensal, (int, float)) else mensal,
            })

    return {'contas': contas, 'confronto': confronto, 'previsao': previsao}

# ----------------------------------------------------------------------------
# CLASSIFICACAO  (conservadora)
#   EXTRAORDINARIA -> removida da base recorrente (so com forte indicio pontual)
#   REVISAR        -> mantida na base, mas sinalizada p/ decisao humana
#   RECORRENTE     -> mantida na base
# ----------------------------------------------------------------------------
EXTRA_CLASSES = [
    # Classes SEMPRE extraordinárias (evento pontual inequívoco)
    # 'reparo no elevador' e 'conserto de bomba' NÃO são mais extra automáticas —
    #   os manuais mostram que são mantidos na base (E=0, I=D).
]
REVISAR_CLASSES = [
    'reparo no elevador', 'conserto de bomba',  # manutenções corretivas: IA/humano decide
    'manutencao pintura', 'pequenas reformas', 'manutencao eletrica',
    'manutencao hidraulica', 'manutencao de cameras', 'manutencao interfone',
    'manutencao antena', 'manutencao de porta', 'manutencao portao',
    'manutencao de sauna', 'manutencao piscina', 'dedetizac', 'descupiniz',
    'limpeza de fossa', 'caixa de gordura', 'limpeza caixa', 'caixa d',
    'extintor', 'mangueira', 'honorarios advocat', 'custas judiciais',
    'despesas cartorio', 'cartorial', 'registro da convencao', 'habite',
    'sistema de combate a incendio', 'laudo', 'autovistoria',
    'rescisao trabalhista', 'indenizacao trabalhista', 'indenizacao judicial',
    'acordo judicial', 'taxa sobre realizacao', 'poco semi', 'confeccao',
    'pensao aliment',  # julgamento humano: deduzir (pontual) ou manter (folha)
]
RECORRENTE_HINTS = [
    'salario', 'inss', 'fgts', 'pis', 'cofins', 'csll', 'ferias',
    '13', 'vale transporte', 'vale aliment', 'cesta basica', 'pensao',
    'plano de assist', 'consult', 'medicina', 'seg. do trabalho',
    'contribuic', 'uniforme', 'adiantamento', 'certificado', 'recolhimento',
    'piso salarial', 'homologac', 'agua do', 'luz do', 'gas do', 'energia',
    'telefone', 'contrato', 'seguro', 'tarifa', 'iof', 'cpmf', 'juros',
    'material de limpeza', 'material de expediente', 'correio', 'xerox',
    'impressao boleto', 'taxa de administrac', 'pro-labore', 'pro labore',
    'reembolso', 'aplicacao financeira', 'manutencao de gas', 'manutencao de jardim',
    'servico de faxina',
]
GENERIC_CLASSES = ['outras despesas', 'outros materiais', 'outros', 'estorno']
# Baldes genéricos no grupo Despesas Diversas: heterogêneos, a decisão de
# manter/excluir é humana (revisão).
DIVERSAS_GENERICAS = ['outras despesa', 'outros', 'estorno', 'diversas']
# Termos inequivocamente de CAPITAL/obra (nunca aparecem em compras rotineiras de consumo)
CAPITAL_KW = ['reforma', 'benfeitoria', 'laudo', 'projeto',
              'reconstruc', 'autovistoria', 'motor', 'bomba nova',
              'camera completa', 'central nova', 'amplificador',
              'projetor', 'elevador novo']
# Valor a partir do qual um item dentro de classe generica recorrente e' sinalizado p/ revisao
BIG_ITEM = 2000.0

def _has(text, keys):
    for k in keys:
        if k in text:
            return k
    return None

def _has_capital(text):
    for keyword in CAPITAL_KW:
        # Projetor é equipamento de iluminação, não um projeto de obra.
        if keyword == 'projeto':
            if re.search(r'\bprojetos?\b', text):
                return keyword
        elif keyword in text:
            return keyword
    return None

def classify(grupo, classe, descricao='', n_meses_classe=None, valor=0.0):
    """Retorna (categoria, motivo). Conservador: so remove (Extraordinaria) com forte indicio pontual."""
    g = _norm(grupo); c = _norm(classe); d = _norm(descricao)
    # 1) Grupo de Obras/Benfeitorias -> sempre extraordinaria
    if 'obras' in g or 'benfeitoria' in g:
        return ('Extraordinaria', 'Grupo Obras/Benfeitorias — evento pontual de capital')
    # 2) classes explicitamente extraordinarias (reparo/conserto corretivo pontual)
    k = _has(c, EXTRA_CLASSES)
    if k:
        return ('Extraordinaria', f'Classe "{classe}" — reparo/conserto pontual (corretiva)')
    # 3) classes para revisar (periodicas/ambiguas)
    k = _has(c, REVISAR_CLASSES)
    if k:
        return ('Revisar', f'Classe "{classe}" — despesa periodica/ambigua, mantida na base p/ revisao')
    # 4) classes genericas -> frequencia mensal decide; capital na descricao escala
    if _has(c, GENERIC_CLASSES):
        ke = _has_capital(d)
        if ke:
            return ('Extraordinaria', f'Conta generica com descricao de capital ("{ke}")')
        recorrente = (n_meses_classe is not None and n_meses_classe >= 6)
        if recorrente:
            if valor and valor >= BIG_ITEM:
                return ('Revisar', f'Item de valor alto (R$ {valor:,.2f}) em conta generica recorrente — revisar')
            return ('Recorrente', f'Conta generica recorrente ({n_meses_classe}/12 meses) — consumo operacional')
        return ('Revisar', f'Conta generica pouco frequente ({n_meses_classe if n_meses_classe is not None else "?"}/12 meses)')
    # 5) recorrentes conhecidas
    k = _has(c, RECORRENTE_HINTS)
    if k:
        return ('Recorrente', f'Despesa recorrente de funcionamento ("{k}")')
    # 6) descricao com forte indicio de capital -> revisar (nao remove automaticamente)
    ke = _has_capital(d)
    if ke:
        return ('Revisar', f'Descricao com possivel obra/capital ("{ke}") — revisar')
    # 7) default conservador por frequencia
    if n_meses_classe is not None and n_meses_classe >= 6:
        return ('Recorrente', f'Classe sem regra; recorrente por frequencia ({n_meses_classe}/12)')
    return ('Revisar', 'Classe sem regra explicita — revisar')


# ===================== GERADOR =====================


# ---------------------------------------------------------------------------
# Fatores medianos de deducao aprendidos do historico (fallback da R3,
# quando o desbai nao permite identificar a parcela extraordinaria).
# fator = parcela DEDUZIDA / base  (mediana dos ajustes manuais 2022-2026)
FATOR_DEDUCAO_HIST = {
    'manutencao eletrica':            0.53,
    'manutencao hidraulica':          0.56,
    'pequenas reformas':              0.42,   # mediana mantida ~58%
    'manutencao portao':              0.46,
    'manutencao pintura':             0.48,
    'manutencao de cameras':          0.25,
    'manutencao antena':              0.21,
    'manutencao interfone':           0.05,
    'manutencao de maquinas':         0.44,
    'manutencao de jardim':           0.17,
    'dedetizac':                      0.33,
    'limpeza de fossa':               0.50,
}
LUMPY_KEYS = list(FATOR_DEDUCAO_HIST.keys())

PESSOAL_PONTUAL = ['rescisao', 'indenizacao trabalhista', 'pensao aliment']
# Classes de gasto pontual por natureza, sempre fora da previsão (feedback
# José Henrique 09/2026: "Sistema de combate a incêndio normalmente é um gasto
# pontual. Não incluir na previsão"). Recarga de extintores NÃO entra aqui.
PONTUAL_FORA = ['combate a incendio']
# Classes recorrentes obrigatórias, sempre integrais na previsão — nenhuma NF
# é deduzida como extraordinária (feedback José Henrique 09/2026: "faltou
# colocar a recarga de extintores"; a previsão manual dele mantém o valor).
SEMPRE_RECORRENTE = ['extintor']
ANUALIZAR = ['contrato', 'pro-labore', 'pro labore', 'taxa de administrac',
             '13. taxa de administrac', '13o taxa']
# Aumento previsto FIXO em 10% (taxa da Porto Real sobre as despesas — feedback
# CEO 07/2026; confirmado 09/2026: é o que o José Henrique usa nas previsões).
# Não é mais editável por sessão nem por env.
INFLACAO = 0.10


def _projecao_ultima_taxa(linha, itens):
    """Regras específicas: pagamento mais recente da mesma conta, por data."""
    nc = _norm(linha['classe'])
    seguro = 'seguro' in nc and any(k in nc for k in ('obrigat', 'condomin', 'incendio'))
    administracao = 'administrac' in nc and '13' not in nc and ('contrato' in nc or 'taxa' in nc)
    if not (seguro or administracao):
        return None
    def mesma_conta(item):
        ci = _norm(item.get('classe'))
        if seguro:
            return 'seguro' in ci and any(k in ci for k in ('obrigat', 'condomin', 'incendio'))
        return ci == nc and _norm(item.get('grupo')) == _norm(linha.get('grupo'))
    pagos = [i for i in itens if mesma_conta(i) and float(i.get('valor_pago') or 0) > 0]
    if not pagos:
        return None
    ultimo = max(pagos, key=lambda i: str(i.get('data') or ''))
    n = 12
    if seguro:
        # Na migração, o mesmo seguro aparece com nomes diferentes. A conta
        # do pagamento vigente concentra a projeção; o legado não soma outra apólice.
        if (_norm(ultimo.get('classe')) != nc
                or _norm(ultimo.get('grupo')) != _norm(linha.get('grupo'))):
            return 0.0, 'Seguro projetado na conta do pagamento mais recente'

        # Apólice vigente: última parcela × total de parcelas da apólice
        # (feedback José 10/2026). O resultado anual é rateado por 12 adiante.
        valor = float(ultimo['valor_pago'])
        n = _total_parcelas_seguro(ultimo, pagos)
        return round(valor * n, 2), f'Última parcela do seguro R$ {valor:.2f} × {n} parcela(s) da apólice'

    valor = float(ultimo['valor_pago'])
    return round(valor * n, 2), f'Última parcela paga R$ {valor:.2f} × {n}'


_RE_PARCELA = re.compile(r'(?:parcela\s*)?\b(\d{1,2})\s*/\s*(\d{1,2})\b', re.IGNORECASE)


def _chave_seguradora(descricao):
    """Duas primeiras palavras do nome da seguradora, sem o prefixo 'Parcela N/M -'."""
    texto = _RE_PARCELA.sub(' ', _norm(descricao))
    palavras = [w for w in re.findall(r'[a-z]{3,}', texto) if w != 'parcela']
    return ' '.join(palavras[:2]) if len(palavras) >= 2 else ''


def _total_parcelas_seguro(ultimo, pagos):
    """Total de parcelas da apólice do pagamento mais recente.

    Alma traz a coluna Parcela ("02/06"); Condo21 e Group trazem "Parcela 2/6"
    na descrição. Sem essa informação, conta os pagamentos mensais seguidos de
    mesmo valor que terminam no último (pagamento único = 1).
    """
    candidatos = [str(ultimo.get('parcela') or '')]
    desc = str(ultimo.get('descricao') or '')
    if 'parcela' in _norm(desc):
        candidatos.append(desc)
    for i, texto in enumerate(candidatos):
        m = _RE_PARCELA.search(texto)
        if m and 1 <= int(m.group(1)) <= int(m.group(2)) <= 12:
            # Coluna "01/01" do Alma é o lançamento sem parcelamento, não a
            # apólice: Chateau Canões (10/2026) tinha "PARCELA 03/06" na descrição.
            if i == 0 and int(m.group(2)) == 1:
                continue
            return int(m.group(2))

    valor = float(ultimo['valor_pago'])
    anteriores = sorted((p for p in pagos if p is not ultimo),
                        key=lambda i: str(i.get('data') or ''), reverse=True)

    # Apólice nova sem "N/M" na descrição (Brisamar IV, 11/2026: Tokio Marine
    # passou de "Parcela 6/6" para só o nome da seguradora): usa o total da
    # apólice anterior da mesma seguradora, em vez de contar só as parcelas
    # já pagas (que subestima o seguro no início da apólice).
    chave = _chave_seguradora(desc)
    if chave:
        for p in anteriores:
            if _chave_seguradora(p.get('descricao')) != chave:
                continue
            m = _RE_PARCELA.search(str(p.get('descricao') or ''))
            if m and 1 <= int(m.group(1)) <= int(m.group(2)) <= 12 and int(m.group(2)) > 1:
                return int(m.group(2))

    def _data(item):
        try:
            return datetime.date.fromisoformat(str(item.get('data') or '')[:10])
        except ValueError:
            return None

    n, data_ref = 1, _data(ultimo)
    for p in anteriores:
        data = _data(p)
        mesmo_valor = abs(float(p['valor_pago']) - valor) <= max(1.0, valor * 0.02)
        if data_ref is None or data is None:
            break
        dias = (data_ref - data).days
        if not mesmo_valor or dias > 45:
            break
        n, data_ref = n + 1, data
    return min(n, 12)


def _eh_fundo_reserva(classe):
    nc = re.sub(r'[^a-z0-9]+', ' ', _norm(classe)).strip()
    return bool(re.fullmatch(r'fundo (?:de )?reserva', nc))


# Compatibilidade com relatórios antigos que separavam aluguel em cenários.
# A previsão atual inclui locações ordinárias identificadas no total.
_RECEITA_NAO_ORDINARIA = ('aluguel', 'cessao', 'locacao')


def _eh_receita_nao_ordinaria(classe):
    nc = _norm(classe)
    return any(t in nc for t in _RECEITA_NAO_ORDINARIA)


def receitas_nao_ordinarias(bal):
    """[{'classe', 'mensal'}] das receitas nao ordinarias do balanual.
    Valor = ultimo mes recebido, nao a media: aluguel e reajustado no meio
    do ano e o mes mais recente pode ainda nao ter entrado (Beach Town 09/2026:
    8.873,05 -> 9.268,95, ultimo mes zerado)."""
    itens = []
    for l in (bal or {}).get('receitas') or []:
        if not _eh_receita_nao_ordinaria(l.get('classe')):
            continue
        recebidos = [v for v in (l.get('monthly') or []) if abs(v) > 0.005]
        if recebidos:
            itens.append({'classe': str(l.get('classe')).strip(),
                          'mensal': round(recebidos[-1], 2)})
    return itens


# O parser conserva todas as contas para conferência; a projeção usa somente
# taxa condominial, reserva e receitas ordinárias identificadas.
_REC_CLASSES_EXCLUIDAS = ('credito', 'debito', 'debitos', 'rendimento',
                          'outros', 'multa', 'juros', 'acrescimo')


def _rec_classe_entra(nome_classe):
    return (_eh_tx_condominio(nome_classe) or _eh_fundo_reserva(nome_classe)
            or _eh_receita_recorrente(nome_classe))


def _eh_tx_condominio(classe):
    nc = re.sub(r'[^a-z0-9]+', ' ', _norm(classe)).strip()
    return bool(re.fullmatch(r'(?:tx|taxa|taxas|cota|cotas) (?:de )?(?:condomin(?:io|ial|iais)|cond)', nc))


def _eh_receita_recorrente(classe):
    nc = _norm(classe)
    # Aluguel de salão, multas e outras entradas eventuais não são recorrentes
    # só por estarem no relatório. Antena e locações explicitamente mensais
    # são reconhecidas; outras receitas confirmadas podem ser incluídas à mão.
    return (not any(t in nc for t in (*_REC_CLASSES_EXCLUIDAS, 'extra', 'complement', 'desconto'))
            and any(t in nc for t in ('aluguel', 'locacao', 'cessao', 'arrendamento'))
            and any(t in nc for t in ('antena', 'telefonia', 'mensal', 'recorrente')))


def _receitas_previstas_documento(rec_doc):
    """Contas projetáveis do mês vigente, com taxa líquida de descontos."""
    contas = (rec_doc or {}).get('por_classe') or {}
    linhas = [{'classe': 'Taxas de Condomínio' if _eh_tx_condominio(classe) else classe,
               'mensal': round(float(valores['lancado']), 2)}
              for classe, valores in contas.items() if _rec_classe_entra(classe)]
    descontos = sum(min(0, float(valores['lancado'])) for classe, valores in contas.items()
                    if _norm(classe) == 'desconto' or
                    (_norm(classe).startswith('desconto') and 'condomin' in _norm(classe)))
    taxa = next((l for l in linhas if _eh_tx_condominio(l['classe'])), None)
    if taxa is not None:
        taxa['mensal'] = round(taxa['mensal'] + descontos, 2)
    return linhas


def parse_rec(path):
    """Parse do REC — Demonstrativo de Receitas por Unidade (Condominio21).
    Fonte principal da receita anual: conserva o valor LANCADO (cobrado)
    por conta do mês vigente. O motor filtra as contas ordinárias antes de
    multiplicar por 12, sem usar a média
    de 12 meses do balanual (que dilui reajustes de taxa feitos no meio
    do ano). A inadimplencia continua tratada separadamente pela regra R8
    — por isso usamos Lancado (cobranca), nao Liquidado (pago).
    Retorna None se o arquivo nao tiver o formato esperado."""
    wb = xlrd.open_workbook(path)
    sh = wb.sheet_by_index(0)

    mes_ref = None
    nome_condominio = None
    for r in range(min(30, sh.nrows)):
        for c in range(sh.ncols):
            texto = str(sh.cell_value(r, c)).strip()
            m = (re.search(r'Contas de\s+(\d{2}/\d{4})', texto, re.I)
                 or re.search(r'Compet[eê]ncia:\s*(\d{2}/\d{4})', texto, re.I))
            if m:
                mes_ref = m.group(1)
        c0 = str(sh.cell_value(r, 0)).strip()
        if (c0 and nome_condominio is None
                and (c0.upper().startswith('COND.') or r > 5)
                and 'DEMONSTRATIVO' not in c0.upper()
                and 'RECEITAS DETALHADAS' not in c0.upper()
                and c0.lower() not in ('unidade', 'fornecedor', 'classe de conta')
                and not re.fullmatch(r'\d+(?:[A-Za-z-]+)?', c0)):
            nome_condominio = c0

    # No layout detalhado, a competência fica nas linhas das unidades e não
    # no cabeçalho inicial.
    if mes_ref is None:
        for r in range(sh.nrows):
            for c in range(sh.ncols):
                texto = str(sh.cell_value(r, c)).strip()
                if re.fullmatch(r'\d{2}/\d{4}', texto):
                    mes_ref = texto
                    break
            if mes_ref:
                break

    header_row = None
    header_kind = None
    for r in range(sh.nrows):
        joined = ' '.join(str(sh.cell_value(r, c)).strip() for c in range(sh.ncols)).lower()
        if 'classe de conta' in joined and 'total lan' in joined:
            header_row = r
            header_kind = 'legacy'
            break
        if 'classe de conta' in joined and 'total (r$)' in joined:
            header_row = r
            header_kind = 'summary'
            break
    if header_row is None:
        return None

    por_classe = {}
    r = header_row + 1
    if header_kind == 'summary':
        header = [str(sh.cell_value(header_row, c)).strip().lower()
                  for c in range(sh.ncols)]
        classe_col = header.index('classe de conta')
        lancado_col = next((c for c, value in enumerate(header)
                            if value.startswith('total (')), 1)
        liquidado_col = next((c for c, value in enumerate(header)
                              if 'total recebido' in value), 2)
        while r < sh.nrows:
            nome = str(sh.cell_value(r, classe_col)).strip()
            if not nome or nome.lower().startswith('total de receitas'):
                break
            lancado = sh.cell_value(r, lancado_col)
            liquidado = sh.cell_value(r, liquidado_col)
            if isinstance(lancado, (int, float)):
                por_classe[nome] = {
                    'lancado': float(lancado),
                    'liquidado': float(liquidado) if isinstance(liquidado, (int, float)) else 0.0,
                }
            r += 1
    else:
        while r < sh.nrows:
            nome = str(sh.cell_value(r, 0)).strip()
            if not nome:
                break
            lancado = sh.cell_value(r, 6)
            liquidado = sh.cell_value(r, 7)
            if isinstance(lancado, (int, float)):
                por_classe[nome] = {
                    'lancado': float(lancado),
                    'liquidado': float(liquidado) if isinstance(liquidado, (int, float)) else float(lancado),
                }
            r += 1

    total_lancado_mes = sum(v['lancado'] for v in por_classe.values())
    total_liquidado_mes = sum(v['liquidado'] for v in por_classe.values())
    fundo_lancado_mes = sum(v['lancado'] for k, v in por_classe.items() if _eh_fundo_reserva(k))

    tx_condominio_lancado_mes = sum(v['lancado'] for k, v in por_classe.items()
                                     if _eh_tx_condominio(k))
    # Subtotal bruto das cobranças fixas, mantido para compatibilidade.
    fixo_lancado_mes = tx_condominio_lancado_mes + fundo_lancado_mes

    return {
        'mes_ref': mes_ref,
        'nome_condominio': nome_condominio,
        'por_classe': por_classe,
        'total_lancado_mes': round(total_lancado_mes, 2),
        'total_liquidado_mes': round(total_liquidado_mes, 2),
        'tx_condominio_mensal': round(tx_condominio_lancado_mes, 2),
        'fundo_reserva_mensal': round(fundo_lancado_mes, 2),
        'tx_condominio_anual': round(tx_condominio_lancado_mes * 12, 2),
        'fundo_reserva_anual': round(fundo_lancado_mes * 12, 2),
        'fixo_anual': round(fixo_lancado_mes * 12, 2),
    }


def _eh_utilidade_repasse(classe):
    """Agua/Gas/Luz/TV/Internet: repasse de consumo, varia mes a mes — a
    media de 12 meses do balanual e mais confiavel que um mes so do REC.
    (Confirmado comparando com previsoes manuais reais: Barramares e
    Caminho do Mar batem exatamente com a media do balanual nessas contas,
    07/2026.)"""
    nc = _norm(classe)
    if any(t in nc for t in _REC_CLASSES_EXCLUIDAS):
        return False
    if 'condominio' in nc or nc.startswith('tx') or _eh_fundo_reserva(classe):
        return False  # essas vem do REC, nao do balanual
    if _eh_receita_nao_ordinaria(classe):
        return False
    return any(t in nc for t in ('agua', 'gas', 'luz', 'tv', 'internet'))


# Superavit "de verdade" precisa de uma margem de seguranca de pelo menos
# R$2.000 POR MES (nao por ano) — feedback confirmado 09/07/2026: R$2.000
# diluidos ao longo do ano (~R$167/mes) e uma folga trivial, nao uma margem
# de seguranca real. O piso ANUAL usado na comparacao (R['cenarios'][...]
# ['resultado'], sempre anual) e portanto R$2.000 x 12 = R$24.000.
# Editavel via env (valor MENSAL) para eventual ajuste por condominio.
SUPERAVIT_MINIMO_MENSAL = float(os.environ.get('PREVISAO_SUPERAVIT_MIN_MENSAL', '2000'))
SUPERAVIT_MINIMO = SUPERAVIT_MINIMO_MENSAL * 12

MSG_SUPERAVIT_INSUFICIENTE = (
    'Atenção: embora a previsão aponte superávit de {valor} no ano, o valor é '
    'inferior a R$ 2.000 por mês (R$ 24.000 no ano) e não constitui margem de '
    'segurança suficiente. Qualquer despesa imprevista (manutenção corretiva, '
    'reajuste de contrato, inadimplência) pode converter o resultado em '
    'déficit. Recomenda-se avaliar reajuste da taxa condominial ou reforço do '
    'fundo de reserva.'
)


def _status_resultado(resultado):
    if resultado >= SUPERAVIT_MINIMO:
        return 'superavit'
    if resultado >= 0:
        return 'superavit_insuficiente'
    return 'deficit'


def _receitas_previstas_balanco(bal):
    """Aplica o mesmo filtro às contas anuais, quando não há REC."""
    contas = defaultdict(lambda: {'lancado': 0.0})
    for linha in (bal or {}).get('receitas') or []:
        contas[linha.get('classe') or '']['lancado'] += float(linha.get('total') or 0)
    # O filtro é independente da unidade do valor; aqui os valores são anuais.
    return _receitas_previstas_documento({'por_classe': contas})


def _receita_fundo_do_balanual(bal):
    """Fallback: deriva receita anual e fundo de reserva do balanual, como
    era feito antes do REC. Usado so quando o REC nao foi enviado (nao
    deveria acontecer no fluxo normal do webapp, onde o REC e obrigatorio;
    existe para manter o motor utilizavel em scripts/analise avulsa)."""
    receitas = _receitas_previstas_balanco(bal)
    fundo = sum(l['mensal'] for l in receitas if _eh_fundo_reserva(l['classe']))
    receita_total = sum(l['mensal'] for l in receitas) + receita_consumo_mensal(bal) * 12
    return receita_total, fundo


def _total_receita_documento(rec_doc):
    """Recompõe a receita ordinária, inclusive em sessões com cache antigo."""
    if not rec_doc.get('por_classe'):
        raise ValueError('Documento de receita sem contas discriminadas: reimporte o relatório para apurar a receita ordinária.')
    return round(sum(l['mensal'] for l in _receitas_previstas_documento(rec_doc)), 2)


def _fundo_reserva_documento(rec_doc):
    return round(sum(l['mensal'] for l in _receitas_previstas_documento(rec_doc)
                     if _eh_fundo_reserva(l['classe'])) * 12, 2)


def _eh_receita_agua(classe):
    """Água cobrada das unidades (rateio de consumo)."""
    nc = re.sub(r'[^a-z0-9]+', ' ', _norm(classe)).strip()
    return 'agua' in nc.split() and not any(t in nc for t in _REC_CLASSES_EXCLUIDAS)


def receitas_consumo(bal):
    """Água cobrada das unidades: é receita e sempre entra (usuária, 23/10/2026).
    Valor varia mês a mês com o consumo → média dos meses com receita no
    balancete (mesma conclusão de _eh_utilidade_repasse, conferida em 07/2026)."""
    receitas = (bal or {}).get('receitas') or []
    n = max((len(l.get('monthly') or []) for l in receitas), default=0)
    meses = [i for i in range(n) if any(abs((l.get('monthly') or [0] * n)[i] or 0) > 0.005
                                        for l in receitas if i < len(l.get('monthly') or []))]
    itens = []
    for l in receitas:
        if not _eh_receita_agua(l.get('classe')) or not meses:
            continue
        monthly = l.get('monthly') or []
        media = sum(monthly[i] for i in meses if i < len(monthly)) / len(meses)
        if abs(media) > 0.005:
            itens.append({'classe': str(l.get('classe')).strip(), 'mensal': round(media, 2)})
    return itens


def receita_consumo_mensal(bal):
    return round(sum(i['mensal'] for i in receitas_consumo(bal)), 2)


def receitas_ordinarias(bal, rec_doc):
    """Composição mensal do documento de receita vigente (sem médias do
    balanual), mais a água cobrada das unidades (média do balancete)."""
    if not rec_doc:
        return [{'classe': l['classe'], 'mensal': round(l['mensal'] / 12, 2)}
                for l in _receitas_previstas_balanco(bal) if not _eh_fundo_reserva(l['classe'])
                ] + receitas_consumo(bal)
    return [l for l in _receitas_previstas_documento(rec_doc)
            if not _eh_fundo_reserva(l['classe'])] + receitas_consumo(bal)


def calcular_cenarios(receita_anual, fundo_reserva_anual, total_previsto,
                      nao_ordinarias=None, ordinarias=None):
    """Cenarios COM e SEM fundo de reserva (feedback CEO 07/2026).
    receita_anual/fundo_reserva_anual vem do REC (fonte principal desde
    07/2026) ou, na ausencia dele, do balanual (fallback).
    Cada cenario tambem classifica o resultado (superavit/insuficiente/deficit).
    nao_ordinarias (aluguel de espaco etc.) NAO entra em receita_anual — vai
    junto so para o relatorio montar as opcoes de calculo."""
    cenarios = {}
    for chave, receita in (('com_fundo', receita_anual),
                           ('sem_fundo', receita_anual - fundo_reserva_anual)):
        resultado = round(receita - (total_previsto or 0), 2)
        cenarios[chave] = {
            'receita_anual': round(receita, 2),
            'receita_mensal': round(receita / 12, 2),
            'resultado': resultado,
            'status_resultado': _status_resultado(resultado),
        }
    cenarios['fundo_reserva_anual'] = round(fundo_reserva_anual, 2)
    cenarios['receitas_ordinarias'] = list(ordinarias or [])
    cenarios['receitas_nao_ordinarias'] = list(nao_ordinarias or [])
    return cenarios

THIN = Side(style='thin', color='CCCCCC')
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
H_FILL = PatternFill('solid', fgColor='1F3864')
H_FONT = Font(bold=True, color='FFFFFF')
SUB_FILL = PatternFill('solid', fgColor='D6E4F0')
WARN_FILL = PatternFill('solid', fgColor='FFF2CC')
EXTRA_FILL = PatternFill('solid', fgColor='FCE4EC')
OK_FILL = PatternFill('solid', fgColor='E2EFDA')
MONEY = '#,##0.00'


def detectar_outliers_estatisticos(des, lumpy_keys):
    """Camada 1 da R3: deteccao estatistica de outliers dentro de cada classe lumpy.

    Usa o metodo MAD (Median Absolute Deviation) que e robusto a distribuicoes
    assimetricas — comum em classes de manutencao onde ha muitos itens pequenos
    e alguns grandes.

    Para cada classe, NFs com valor > mediana + 3*MAD*1.4826 sao consideradas
    outliers (provavel extraordinario).

    Retorna: {(grupo_norm, classe_norm): valor_total_outliers}
    Requer minimo de 3 NFs na classe para ter significancia estatistica.
    """
    import statistics

    # Agrupa NFs por (grupo, classe) para classes lumpy E genericas de Diversas
    GENERIC_DIVERSAS = ['outras despesa', 'outros', 'estorno', 'diversas']
    nfs_por_classe = defaultdict(list)
    for it in des['itens']:
        ng = _norm(it['grupo'] or '')
        nc = _norm(it['classe'] or '')
        if any(k in nc for k in lumpy_keys) or ('diversas' in ng and any(k in nc for k in GENERIC_DIVERSAS)):
            nfs_por_classe[(ng, nc)].append(it['valor_pago'])

    outliers = {}
    for (ng, nc), valores in nfs_por_classe.items():
        n = len(valores)
        if n < 3:
            continue  # poucos dados = sem significancia estatistica
        try:
            mediana = statistics.median(valores)
        except Exception:
            continue
        if mediana < 0.01:
            continue  # valores zerados
        # MAD = median absolute deviation
        desvios = [abs(v - mediana) for v in valores]
        try:
            mad = statistics.median(desvios)
        except Exception:
            continue
        if mad < 0.01:
            # MAD zero = valores identicos — usa media + 2*desvio padrao como fallback
            try:
                media = statistics.mean(valores)
                std = statistics.stdev(valores)
            except Exception:
                continue
            if std < 0.01:
                continue
            threshold = media + 2.0 * std
        else:
            # 1.4826 = fator de consistencia para distribuicao normal
            threshold = mediana + 3.0 * mad * 1.4826

        total_outliers = sum(v for v in valores if v > threshold)
        if total_outliers > 0:
            outliers[(ng, nc)] = round(total_outliers, 2)

    return outliers


IA_SISTEMA_LUMPY = """\
Voce e um analista financeiro de condominios no Brasil especializado em previsao orcamentaria.

TAREFA: Para cada classe de manutencao abaixo, analise o padrao de gastos e determine qual
percentual do total deve ser considerado EXTRAORDINARIO (nao recorrente) para o orcamento.

CONTEXTO — O QUE E EXTRAORDINARIO:
- Reparos de grande porte: pintura externa completa, reforma de fachada, troca de sistema inteiro
- Substituicao de equipamentos: bomba nova, motor de portao novo, central de cameras nova
- Obras pontuais: impermeabilizacao, reconstrucao de calcada, troca de encanamento
- Manutencoes corretivas de alto valor, claramente acima do padrao mensal da classe

O QUE E RECORRENTE (manter na base):
- Pequenos reparos e retoques mensais/bimestrais/trimestrais
- Material de consumo para manutencao preventiva (tinta, rolo, lixa, conectores, lampadas)
- Visitas tecnicas periodicas de rotina
- Substituicao de pecas de desgaste normal (rolamentos, vedacoes, filtros)

OUTLIERS ESTATISTICOS ja foram detectados e serao deduzidos automaticamente.
Sua funcao e encontrar itens extraordinarios que o metodo estatistico NAO pegou
(ex.: valores medios mas descricao indica evento pontual).

IMPORTANTE: Seja conservador. Na duvida, mantenha como recorrente.
Itens de baixo valor ou claramente rotineiros devem ficar na base.

Responda APENAS com JSON: {"classes": {"nome da classe": {"pct": 0.XX, "justificativa": "<=25 palavras"}, ...}}
"""


def ia_analisar_classes_lumpy(itens, nome_condo, outliers_por_classe):
    """Camada 2 da R3: IA analisa cada classe lumpy e recomenda % de deducao.

    Diferente de ia_classificar_revisar() que classifica NF por NF,
    esta funcao analisa a CLASSE INTEIRA e sugere um percentual de deducao,
    exatamente como o especialista humano faz.

    Retorna: {(grupo_norm, classe_norm): pct_deducao}
    """
    if not _ia_disponivel():
        return {}

    # Agrupa NFs por classe lumpy
    classes = defaultdict(list)
    for it in itens:
        ng = _norm(it['grupo'] or '')
        nc = _norm(it['classe'] or '')
        if any(k in nc for k in LUMPY_KEYS):
            classes[(ng, nc)].append(it)

    if not classes:
        return {}

    logger.info('Enviando %d classes para IA...', len(classes))
    logger.debug('Classes para IA:')
    for (ng, nc), nfs in classes.items():
        total_classe = sum(it['valor_pago'] for it in nfs)
        logger.debug('  %s: %d NFs, total=R$ %.2f', nc, len(nfs), total_classe)

    # Monta o prompt com todas as classes
    blocos = []
    for (ng, nc), nfs in classes.items():
        total_classe = sum(it['valor_pago'] for it in nfs)
        n_nfs = len(nfs)
        extra_est = outliers_por_classe.get((ng, nc), 0.0)
        # Lista as NFs (ordenadas por valor decrescente, top 15)
        nfs_ord = sorted(nfs, key=lambda x: x['valor_pago'], reverse=True)[:15]
        nfs_txt = '\n'.join(
            f"    R${it['valor_pago']:,.2f} | {it['data']} | "
            f"{(it['descricao'] or it['fornecedor'] or '')[:100]}"
            for it in nfs_ord)
        blocos.append(
            f"CLASSE: {nfs[0]['classe']} (grupo: {nfs[0]['grupo']})\n"
            f"  Total 12 meses: R${total_classe:,.2f} | NFs: {n_nfs}\n"
            f"  Outliers estatisticos ja detectados: R${extra_est:,.2f}\n"
            f"  Lancamentos (maiores valores):\n{nfs_txt}"
        )

    prompt = (f'Condominio: {nome_condo}\n\n'
              f'Analise cada classe de manutencao e determine o % extraordinario:\n\n'
              + '\n\n'.join(blocos))

    resp = _claude_chat(IA_SISTEMA_LUMPY, prompt, max_tokens=4000)
    if not resp:
        return {}

    try:
        data = _extrai_json(resp)
    except Exception:
        logger.warning('Falha ao extrair JSON da resposta IA para classes lumpy')
        return {}

    data = data if isinstance(data, dict) else {}
    logger.info('IA retornou %% para %d classes', len(data.get('classes') or {}))
    resultado = {}
    for nome_classe, info in (data.get('classes') or {}).items():
        if not isinstance(info, dict):
            continue
        try:
            pct = float(info.get('pct', 0))
        except (ValueError, TypeError):
            pct = 0.0
        pct = max(0.0, min(1.0, pct))  # clamp 0..1
        # Busca o par (ng, nc) que casa com o nome da classe
        nc_norm = _norm(nome_classe)
        for (ng, nc) in classes:
            if nc_norm in nc or nc in nc_norm:
                resultado[(ng, nc)] = pct
                break

    return resultado


def _ws_header(ws, row, headers, widths=None):
    for j, h in enumerate(headers, 1):
        c = ws.cell(row, j, h)
        c.fill = H_FILL; c.font = H_FONT; c.border = BORDER
        c.alignment = Alignment(horizontal='center', wrap_text=True)
    if widths:
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w


def analisar(folder, progress_callback=None, inflacao_pct=None):
    """Executa parsing + classificacao + regras; retorna dict com tudo.
    Usa IA (Claude API) como parser principal; fallback para parsers rigidos.
    inflacao_pct: fracao (ex.: 0.10); default INFLACAO (editavel na interface)."""
    inflacao_pct = INFLACAO if inflacao_pct is None else float(inflacao_pct)
    t0 = time.time()
    nome = os.path.basename(folder.rstrip('/'))
    logger.info('=== INICIO analisar(): %s ===', folder)

    # --- IA-powered parsing (substitui os 4 parsers rigidos) ---
    logger.info('Passo 1/6: Carregando relatorios...')
    ia_dados = None
    mixed_data = None
    group_data = None
    selected_data = None
    config_path = os.path.join(folder, 'importacao.json')
    import_config = {}
    if os.path.exists(config_path):
        import json
        with open(config_path, encoding='utf-8') as config_file:
            import_config = json.load(config_file)
    if import_config.get('sistemas'):
        from parsers_sistemas import load_selected
        selected_data = load_selected(folder, sys.modules[__name__])
        ia_dados = selected_data
    elif os.path.exists(os.path.join(folder, 'group_bal.xlsx')):
        from parsers_group import load_group
        group_data = load_group(folder, sys.modules[__name__])
        ia_dados = group_data
    elif os.path.exists(os.path.join(folder, 'alma_fin.xlsx')):
        from parsers_alma import load_mixed
        mixed_data = load_mixed(folder, sys.modules[__name__])
        ia_dados = mixed_data
    else:
        try:
            from ia_parser import ia_parse_pasta
            ia_dados = ia_parse_pasta(folder)
        except Exception as e:
            logger.warning('ia_parser indisponivel (%s) — usando parsers rigidos', e)

    if ia_dados:
        bal = ia_dados['bal']
        des = ia_dados['des']
        sin = ia_dados['sin']
        ina = ia_dados['inad'] if ia_dados['inad'] and ia_dados['inad'].get('itens') else None
    else:
        # --- Fallback: parsers rigidos originais ---
        bal = parse_balanual(os.path.join(folder, 'balanual.xls'))
        des = parse_desbai(os.path.join(folder, 'desbai06.xls'))
        sin_path = os.path.join(folder, 'dessin02.xls')
        sin = parse_dessin(sin_path) if os.path.exists(sin_path) else {'grand_total': None}
        inad_path = os.path.join(folder, 'inad01.xls')
        ina = parse_inad(inad_path) if os.path.exists(inad_path) else None

    # --- REC (Demonstrativo de Receitas por Unidade) — fonte principal da
    # receita anual desde 07/2026. Parse independente do ia_parser (arquivo
    # estruturado, nao precisa de IA). Obrigatorio no fluxo do webapp
    # (main.py exige o upload); aqui fica opcional para permitir uso deste
    # motor em scripts/analises avulsas sem REC disponivel.
    rec_doc = (selected_data or group_data or mixed_data or {}).get('rec')
    rec_path = os.path.join(folder, 'rec02.xls')
    if not selected_data and not mixed_data and not group_data and os.path.exists(rec_path):
        try:
            rec_doc = parse_rec(rec_path)
        except Exception as e:
            logger.warning('Falha ao parsear REC (%s) — usando balanual para receita', e)
    if rec_doc:
        receita_mensal_documento = _total_receita_documento(rec_doc) + receita_consumo_mensal(bal)
        receita_anual = round(receita_mensal_documento * 12, 2)
        fundo_reserva_anual = _fundo_reserva_documento(rec_doc)
        logger.info('Receita ordinária do documento %s R$ %.2f × 12 = R$ %.2f',
                    rec_doc.get('mes_ref'), receita_mensal_documento, receita_anual)
    else:
        receita_anual, fundo_reserva_anual = _receita_fundo_do_balanual(bal)
        logger.warning('REC nao encontrado — usando receita do balanual (fallback): R$ %.2f',
                       receita_anual)

    logger.info('balanual: %d receitas, %d despesas, total=R$ %.2f',
                len(bal['receitas']), len(bal['despesas']), bal.get('total_despesas', 0))
    logger.info('desbai06: %d itens, periodo=%s a %s',
                len(des['itens']),
                des['periodo'][0] if des['periodo'][0] else '?',
                des['periodo'][1] if des['periodo'][1] else '?')
    logger.info('dessin02: total=R$ %.2f', sin['grand_total'] if sin and sin['grand_total'] else 0)
    if ina and ina['itens']:
        logger.info('inad01: %d unidades inadimplentes, total=R$ %.2f',
                    len(set(i.get('unidade', '?') for i in ina['itens'])), ina['total'])

    # --- Cross-check entre relatorios ---
    tot_bal = bal.get('total_despesas', 0)
    tot_des = des.get('grand_total', 0)
    tot_sin = (sin.get('grand_total') or 0) if sin else 0
    divergencias = list((selected_data or group_data or mixed_data or {}).get('divergencias', []))
    if tot_bal > 0 and tot_des > 0:
        pct = abs(tot_bal - tot_des) / max(tot_bal, tot_des)
        if pct > 0.05:
            divergencias.append(f'balanual (R${tot_bal:,.2f}) vs desbai06 (R${tot_des:,.2f}) = {pct:.1%}')
    if tot_bal > 0 and tot_sin > 0:
        pct = abs(tot_bal - tot_sin) / max(tot_bal, tot_sin)
        if pct > 0.05:
            divergencias.append(f'balanual (R${tot_bal:,.2f}) vs dessin02 (R${tot_sin:,.2f}) = {pct:.1%}')
    if divergencias:
        logger.warning('AVISOS DE IMPORTACAO E CONFERENCIA DOS RELATORIOS:')
        for d in divergencias:
            logger.warning('  %s', d)

    prev_paths = glob.glob(os.path.join(folder, 'Previs*.xlsx'))
    manual = parse_previsao(prev_paths[0]) if prev_paths else None

    freq = {_norm(l['classe']): l['n_meses'] for l in bal['despesas']}

    if progress_callback:
        progress_callback({'fase': 'Relatórios carregados', 'passo': 1, 'total': 6, 'detalhe': f'{len(des["itens"])} itens encontrados'})

    # --- classificar lancamentos do desbai ---
    logger.info('Passo 2/6: Classificando %d itens do desbai06...', len(des['itens']))
    for it in des['itens']:
        nm = freq.get(_norm(it['classe']))
        cat, mot = classify(it['grupo'], it['classe'], it['descricao'], nm, it['valor_pago'])
        if it.get('classificacao_pendente') and cat == 'Revisar':
            cat, mot = 'Revisar', (
                'Lançamento sem correspondência exata no demonstrativo; '
                'confirmar se é ordinário ou extraordinário.'
            )
        it['cat'], it['motivo'], it['n_meses'] = cat, mot, nm
    # Contagens
    n_extra = sum(1 for it in des['itens'] if it['cat'] == 'Extraordinaria')
    n_rec = sum(1 for it in des['itens'] if it['cat'] == 'Recorrente')
    n_rev = sum(1 for it in des['itens'] if it['cat'] == 'Revisar')
    logger.info('  Extraordinaria: %d | Recorrente: %d | Revisar: %d', n_extra, n_rec, n_rev)

    if progress_callback:
        progress_callback({'fase': 'Classificação inicial concluída', 'passo': 2, 'total': 6, 'detalhe': f'{n_extra} extraordinários, {n_rev} em revisão'})

    # --- IA: reclassifica itens "Revisar" ANTES de montar extra_por_classe ---
    # As sugestoes da IA alimentam o calculo do R3; nao sao so para exibicao.
    # O manual (quando presente) e passado como referencia de calibracao.
    logger.info('Passo 3/6: IA — reclassificando itens Revisar...')
    sugestoes_ia = ia_classificar_revisar(des['itens'], nome, manual=manual)
    logger.info('  IA sugeriu reclassificar %d itens', len(sugestoes_ia))
    aplicar_avaliacoes_ia(des['itens'], sugestoes_ia)

    if progress_callback:
        progress_callback({'fase': 'IA analisando itens ambíguos', 'passo': 3, 'total': 6, 'detalhe': f'{len(sugestoes_ia)} sugestões recebidas'})

    # --- R3 Camada 1: deteccao estatistica de outliers ---
    logger.info('Passo 4/6: R3 Camada 1 — deteccao estatistica (MAD)...')
    outliers_estatisticos = detectar_outliers_estatisticos(des, LUMPY_KEYS)
    if outliers_estatisticos:
        logger.info('  %d classes com outliers', len(outliers_estatisticos))
        for (ng, nc), total in sorted(outliers_estatisticos.items()):
            logger.debug('  %s: R$ %.2f em outliers', nc, total)
        # Marca apenas as NFs que sao outliers individuais (para o frontend)
        # Recalcula thresholds por classe para identificar quais NFs especificas
        import statistics as _st
        nfs_por_classe = defaultdict(list)
        for it in des['itens']:
            ng = _norm(it['grupo'] or ''); nc = _norm(it['classe'] or '')
            if (ng, nc) in outliers_estatisticos:
                nfs_por_classe[(ng, nc)].append(it)
            # Tambem marca outliers em classes genericas de Diversas
            elif 'diversas' in ng and any(k in nc for k in ('outras despesa', 'outros', 'estorno', 'diversas')):
                nfs_por_classe[(ng, nc)].append(it)
        for (ng, nc), nfs in nfs_por_classe.items():
            valores = [it['valor_pago'] for it in nfs]
            mediana = _st.median(valores)
            mad = _st.median([abs(v - mediana) for v in valores])
            if mad < 0.01:
                continue
            threshold = mediana + 3.0 * mad * 1.4826
            for it in nfs:
                # Um valor alto sozinho nao substitui a avaliacao contextual da IA.
                if (it['valor_pago'] > threshold and it['cat'] != 'Extraordinaria'
                        and not it.get('classificacao_pendente')
                        and not (it.get('motivo') or '').startswith('IA:')):
                    it['cat'] = 'Extraordinaria'
                    it['motivo'] = (f'Outlier estatistico (MAD): R${it["valor_pago"]:,.2f} > '
                                    f'mediana + 3*MAD (R${threshold:,.2f}) na classe {it["classe"]}')

    if progress_callback:
        progress_callback({'fase': 'Detectando outliers estatísticos', 'passo': 4, 'total': 6, 'detalhe': f'{len(outliers_estatisticos)} classes com outliers'})

    # --- R3 Camada 2: IA analisa cada classe lumpy e sugere % de deducao ---
    logger.info('Passo 5/6: R3 Camada 2 — IA por classe...')
    pct_ia_por_classe = ia_analisar_classes_lumpy(des['itens'], nome, outliers_estatisticos)
    n_classes_ia = len(pct_ia_por_classe)
    n_com_deducao = sum(1 for v in pct_ia_por_classe.values() if v > 0)
    logger.info('  IA analisou %d classes, %d com deducao recomendada', n_classes_ia, n_com_deducao)

    if progress_callback:
        progress_callback({'fase': 'IA analisando classes de manutenção', 'passo': 5, 'total': 6, 'detalhe': f'{len(pct_ia_por_classe)} classes avaliadas'})

    # --- Acumula NFs classificadas como Extraordinaria (NF por NF, método tradicional) ---
    extra_por_classe = defaultdict(float)
    for it in des['itens']:
        if it['cat'] == 'Extraordinaria':
            extra_por_classe[(_norm(it['grupo'] or ''), _norm(it['classe'] or ''))] += it['valor_pago']

    # --- montar plano de contas com deducoes (a partir do balanual) ---
    logger.info('Passo 6/6: Aplicando regras R1-R8...')
    linhas = []          # uma por classe do balanual
    desconsider = 0.0    # R1 (obras)
    media_ult, notas_r6, alertas_r6 = _parcelas_r6(bal['despesas'])  # R6
    for i_lin, l in enumerate(bal['despesas']):
        g, c = l['grupo'] or '', l['classe']
        ng, nc = _norm(g), _norm(c)
        base = l['total']
        ded = 0.0
        regra = ''
        final = base
        ultima_taxa = _projecao_ultima_taxa(l, des['itens'])
        # R1 obras
        if 'obras' in ng or 'benfeitoria' in ng:
            desconsider += base
            ded = base; final = 0.0
            regra = 'R1: grupo Obras/Benfeitorias desconsiderado'
        elif any(k in nc for k in PONTUAL_FORA):
            ded = base; final = 0.0
            regra = 'Pontual: Sistema de Combate a Incêndio fora da previsão'
        elif any(k in nc for k in SEMPRE_RECORRENTE):
            regra = 'Recorrente obrigatória: Recarga de Extintores mantida integral'
        elif ultima_taxa is not None:
            final, regra = ultima_taxa
            ded = base - final
        # R4 diversas (exceto seguro e manutenções)
        elif 'diversas' in ng and 'seguro' not in nc:
            # Itens de manutenção/reparo no grupo Diversas NÃO são "diversas" —
            # estão mal classificados no grupo. Manter na base (como os manuais fazem).
            if any(k in nc for k in ('reparo', 'conserto', 'manutencao', 'bomba', 'portao', 'elevador')):
                ded = min(extra_por_classe.get((ng, nc), 0.0), base)
                final = base - ded
                regra = ('R4: lançamentos extraordinários identificados e removidos'
                         if ded > 0.005 else
                         'Recorrente: manutencao em grupo Diversas — mantida integral')
            else:
                # Demais contas (genéricas ou não) ficam na própria linha: só os
                # lançamentos marcados como extraordinários saem (José, 22/10/2026).
                ex = extra_por_classe.get((ng, nc), 0.0)
                if ex > 0:
                    ded = min(ex, base)
                    regra = f'R4: {ded/base:.0%} extraordinário — removido da previsão'
                else:
                    ded = 0.0
                    regra = 'R4: sem itens extraordinarios — mantido integral'
                final = base - ded
        # R5 desligada (José 10/2026): cartório/honorários ficam na própria linha
        # "Despesas Cartoriais e Honorários", como no modelo dele.
        elif 'cartoriais' in ng or 'honorarios' in ng:
            ded = min(extra_por_classe.get((ng, nc), 0.0), base)
            final = base - ded
            regra = ('Cartoriais: extraordinários removidos' if ded > 0.005
                     else 'Cartoriais: mantido na linha própria')
        # R2 pessoal pontual — pensao alimenticia CONTINUA (6+ meses) e
        # desconto em folha repassado, nao custo extra: fica na base
        # (aprendido do manual 2023: Quezia manteve pensao de 11 meses)
        elif any(k in nc for k in PESSOAL_PONTUAL):
            ded = min(extra_por_classe.get((ng, nc), 0.0), base)
            final = base - ded
            regra = ('R2: lançamentos pontuais identificados'
                     if ded > 0.005 else
                     'R2: item de pessoal mantido na previsão')
        # R6 anualizacao
        elif any(k in nc for k in ANUALIZAR) and '13' not in nc:
            previsto = round(media_ult.get(i_lin, base / 12.0) * 12, 2)
            ex = min(extra_por_classe.get((ng, nc), 0.0), previsto)
            final = previsto - ex
            ded = base - final
            regra = ('R6: parcela vigente x 12 menos lançamentos extraordinários'
                     if ex > 0.005 else 'R6: parcela vigente x 12')
            if i_lin in notas_r6:
                regra += f' ({notas_r6[i_lin]})'
        # R3 lumpy — somente lançamentos marcados individualmente entram na dedução.
        elif any(k in nc for k in LUMPY_KEYS):
            # NF por NF: NFs marcadas como Extraordinaria pelo MAD + IA NF-by-NF.
            # Uma sugestão percentual para toda a classe não pode deduzir itens
            # que não estejam identificados na trilha de auditoria.
            extra_humano = extra_por_classe.get((ng, nc), 0.0)
            ex = extra_humano

            if ex > 0:
                ded = min(ex, base)
                regra = f'R3: lançamentos extraordinários identificados R${extra_humano:,.2f}'
            else:
                ded = 0.0
                regra = 'R3: sem itens extraordinarios — mantido integral'
            final = base - ded
        else:
            ded = min(extra_por_classe.get((ng, nc), 0.0), base)
            final = base - ded
            regra = ('Lancamentos extraordinarios identificados — removidos da previsao'
                     if ded > 0.005 else 'Recorrente: mantida integral')
        linhas.append({'grupo': g, 'classe': c, 'base': base, 'deducao': ded,
                       'final': final, 'regra': regra, 'n_meses': l['n_meses'],
                       'monthly': l['monthly']})

    base_total = sum(l['base'] for l in linhas)
    subtotal = sum(l['final'] for l in linhas)
    total_previsto = subtotal * (1 + inflacao_pct)

    # Log R1-R8 summary
    r1 = [(l['classe'], l['deducao']) for l in linhas if l['regra'].startswith('R1')]
    r2 = [(l['classe'], l['deducao']) for l in linhas if l['regra'].startswith('R2')]
    r3 = [(l['classe'], l['deducao']) for l in linhas if l['regra'].startswith('R3')]
    r4 = [(l['classe'], l['deducao']) for l in linhas if l['regra'].startswith('R4')]
    r6 = [(l['classe'], l['deducao']) for l in linhas if l['regra'].startswith('R6')]
    if r1:
        logger.info('  R1 (Obras): %d classes, R$ %.2f desconsiderados', len(r1), sum(v for _, v in r1))
    if r2:
        logger.info('  R2 (Pessoal): %d classes, R$ %.2f deduzidos', len(r2), sum(v for _, v in r2))
    if r3:
        logger.info('  R3 (Manutencao): %d classes, R$ %.2f deduzidos', len(r3), sum(v for _, v in r3))
    if r4:
        logger.info('  R4 (Diversas): %d classes, R$ %.2f deduzidos', len(r4), sum(v for _, v in r4))
    if r6:
        logger.info('  R6 (Anualizacao): %d contratos anualizados', len(r6))

    logger.info('=== RESULTADO ===')
    logger.info('  Base total:    R$ %12.2f', base_total)
    logger.info('  Desconsideracoes: R$ %10.2f', desconsider)
    logger.info('  Subtotal:      R$ %12.2f', subtotal)
    logger.info('  Inflacao (%.1f%%): R$ %10.2f', inflacao_pct * 100, subtotal * inflacao_pct)
    logger.info('  Total previsto: R$ %12.2f', total_previsto)
    if divergencias:
        for d in divergencias:
            logger.warning('  %s', d)
    logger.info('Tempo total: %.1fs', time.time() - t0)
    logger.info('=== FIM analisar() ===')

    # --- inadimplencia (R8) ---
    # Regra: unidade e critica se ficou >= 3 meses CONSECUTIVOS sem pagar.
    # Impacto: abate da receita a taxa mensal da unidade × meses consecutivos devidos.
    # O arquivo inad01 ja traz o total calculado.
    inad_res = (selected_data or mixed_data or {}).get('inad')
    inad_res = inad_res if inad_res and inad_res.get('regra') in REGRAS_INAD_2_MESES else None
    if inad_res is None and ina and ina['itens']:
        data_base = ina['data_base']
        # Agrupar por unidade e extrair meses consecutivos
        unidade_meses = defaultdict(set)   # unidade -> set de meses (MM/AAAA)
        unidade_itens = defaultdict(list)  # unidade -> itens
        for i in ina['itens']:
            u = i['unidade'] or 'desconhecida'
            unidade_meses[u].add(i['mes_ref'])
            unidade_itens[u].append(i)

        # >= 3 meses CONSECUTIVOS de dívida, e a sequência tem de ser a atual
        unidades_criticas = _unidades_criticas_condo21(unidade_meses, unidade_itens, data_base)

        # Totais
        todos_itens = ina['itens']
        critica_ids = set()
        for u, info in unidades_criticas.items():
            for i in unidade_itens[u]:
                critica_ids.add(id(i))

        crit = sum(i['valor'] for i in todos_itens if id(i) in critica_ids)
        rec = sum(i['valor'] for i in todos_itens if id(i) not in critica_ids)
        impacto_mensal = sum(info['impacto'] for info in unidades_criticas.values())

        # Marcar cada item como critico ou nao
        for i in todos_itens:
            i['critica'] = id(i) in critica_ids

        inad_res = {'total': ina['total'], 'critica': crit, 'recente': rec,
                    'data_base': ina['data_base'], 'itens': todos_itens,
                    'unidades_criticas': len(unidades_criticas),
                    'unidades_criticas_detalhe': unidades_criticas,
                    'impacto_mensal_receita': impacto_mensal}

    if progress_callback:
        progress_callback({'fase': 'Cálculos finalizados', 'passo': 6, 'total': 6, 'detalhe': f'Total previsto: R$ {total_previsto:,.2f}'})

    return {'bal': bal, 'des': des, 'sin': sin, 'inad': inad_res,
            'manual': manual, 'linhas': linhas, 'sugestoes_ia': sugestoes_ia,
            'desconsideracoes': desconsider, 'base_total': base_total,
            'subtotal': subtotal, 'total_previsto': total_previsto,
            'inflacao_pct': inflacao_pct,
            'rec': rec_doc, 'receita_anual': receita_anual,
            'fundo_reserva_anual': fundo_reserva_anual,
            'cenarios': calcular_cenarios(receita_anual, fundo_reserva_anual, total_previsto,
                                  [],
                                  receitas_ordinarias(bal, rec_doc)),
            'outliers_estatisticos': outliers_estatisticos,
            'pct_ia_por_classe': pct_ia_por_classe,
            'divergencias': divergencias,
            'alertas_r6': alertas_r6,
            'origem_sistema': selected_data['origem_sistema'] if selected_data else ('group' if group_data else ('misto' if mixed_data else 'condo21')),
            'sistemas': selected_data['sistemas'] if selected_data else (['group'] if group_data else (['condo21', 'alma'] if mixed_data else ['condo21'])),
            'inadimplencia_apurada': selected_data.get('inadimplencia_apurada', True) if selected_data else not bool(group_data),
            'cobertura': (selected_data or group_data or mixed_data or {}).get('cobertura', {})}


# ---------------------------------------------------------------------------
def recalcular(R, inflacao_pct=None):
    """Reaplica as regras R1-R8 com a classificacao ja decidida pelo humano.
    Usado pelo webapp apos o usuario aprovar/reprovar itens na interface.
    Retorna o mesmo dict R, atualizado com as novas linhas e subtotais.
    inflacao_pct: fracao; default = valor ja gravado em R ou INFLACAO."""
    if inflacao_pct is None:
        inflacao_pct = float(R.get('inflacao_pct') or INFLACAO)
    else:
        inflacao_pct = float(inflacao_pct)
    # --- recalcular com as mesmas regras do analisar() ---
    # extra_por_classe reflete as decisoes humanas (itens aprovados como Extraordinaria)
    extra_por_classe = defaultdict(float)
    for it in R['des']['itens']:
        if it['cat'] == 'Extraordinaria':
            extra_por_classe[(_norm(it['grupo'] or ''), _norm(it['classe'] or ''))] += it['valor_pago']

    # Recupera dados da R3 em 2 camadas (calculados no analisar)
    outliers_est = R.get('outliers_estatisticos', {})
    pct_ia_classe = R.get('pct_ia_por_classe', {})

    bal = R['bal']
    media_ult, notas_r6, alertas_r6 = _parcelas_r6(bal['despesas'])  # R6

    linhas, desconsider = [], 0.0
    for i_lin, l in enumerate(bal['despesas']):
        g, c = l['grupo'] or '', l['classe']
        ng, nc = _norm(g), _norm(c)
        base = l['total']
        ded, regra, final = 0.0, '', base
        ultima_taxa = _projecao_ultima_taxa(l, R['des']['itens'])
        if 'obras' in ng or 'benfeitoria' in ng:
            # R1: capital, sempre fora — mesmo que a revisão tenha marcado
            # "manter" (feedback José Henrique 09/2026: "despesas com
            # obras/benfeitorias devem ser desconsideradas").
            ded, final = base, 0.0
            desconsider += ded
            regra = 'R1: Obras/Benfeitorias'
        elif any(k in nc for k in PONTUAL_FORA):
            ded, final = base, 0.0
            regra = 'Pontual: Sistema de Combate a Incêndio fora da previsão'
        elif any(k in nc for k in SEMPRE_RECORRENTE):
            regra = 'Recorrente obrigatória: Recarga de Extintores mantida integral'
        elif ultima_taxa is not None:
            final, regra = ultima_taxa
            ded = base - final
        elif 'diversas' in ng and 'seguro' not in nc:
            # Mesma lógica do analisar(): manutenção mal-classificada fica na base;
            # demais contas ficam na própria linha, menos extraordinários (sem provisão).
            if any(k in nc for k in ('reparo', 'conserto', 'manutencao', 'bomba', 'portao', 'elevador')):
                ex = min(extra_por_classe.get((ng, nc), 0.0), base)
                ded, final = ex, base - ex
                regra = ('R4: lançamentos extraordinários identificados e removidos'
                         if ex > 0.005 else
                         'Recorrente: manutencao em grupo Diversas — mantida integral')
            else:
                ex = extra_por_classe.get((ng, nc), 0.0)
                if ex > 0:
                    ded = min(ex, base)
                    regra = f'R4: {ded/base:.0%} extraordinário — removido da previsão'
                else:
                    regra = 'R4: sem extraordinarios — mantido integral'
                final = base - ded
        elif 'cartoriais' in ng or 'honorarios' in ng:  # R5 desligada (ver acima)
            ded = min(extra_por_classe.get((ng, nc), 0.0), base)
            final = base - ded
            regra = ('Cartoriais: extraordinários removidos' if ded > 0.005
                     else 'Cartoriais: mantido na linha própria')
        elif any(k in nc for k in PESSOAL_PONTUAL):
            ded = min(extra_por_classe.get((ng, nc), 0.0), base)
            final = base - ded
            regra = ('R2: lançamentos pontuais identificados'
                     if ded > 0.005 else 'R2: mantido na revisão')
        elif any(k in nc for k in ANUALIZAR) and '13' not in nc:
            previsto = round(media_ult.get(i_lin, base / 12.0) * 12, 2)
            ex = min(extra_por_classe.get((ng, nc), 0.0), previsto)
            final = previsto - ex
            ded, regra = base - final, 'R6: parcela vigente x 12'
            if ex > 0.005:
                regra = 'R6: parcela vigente x 12 menos lançamentos extraordinários'
            if i_lin in notas_r6:
                regra += f' ({notas_r6[i_lin]})'
        elif any(k in nc for k in LUMPY_KEYS):
            # R3: só os lançamentos extraordinários identificados são deduzidos.
            extra_humano = extra_por_classe.get((ng, nc), 0.0)
            ex = extra_humano
            if ex > 0:
                ded = min(ex, base)
                regra = f'R3: lançamentos extraordinários identificados R${extra_humano:,.2f}'
            else:
                ded = 0.0
                regra = 'R3: sem itens extraordinarios — mantido integral'
            final = base - ded
        else:
            ex = extra_por_classe.get((ng, nc), 0.0)
            if ex > 0:
                ded = min(ex, base)
                regra = 'Deducao aprovada na revisao (NFs extraordinarias)'
            final = base - ded
            if not regra:
                regra = 'Recorrente'
        linhas.append({'grupo': g, 'classe': c, 'base': base, 'deducao': ded,
                       'final': final, 'regra': regra, 'n_meses': l['n_meses'],
                       'monthly': l['monthly']})

    base_total = sum(l['base'] for l in linhas)
    subtotal = sum(l['final'] for l in linhas)
    total_previsto = subtotal * (1 + inflacao_pct)
    # Recompõe a receita do documento também em sessões com cache antigo.
    receita_anual = R.get('receita_anual')
    fundo_reserva_anual = R.get('fundo_reserva_anual')
    if R.get('rec'):
        receita_anual = round((_total_receita_documento(R['rec']) + receita_consumo_mensal(bal)) * 12, 2)
        fundo_reserva_anual = _fundo_reserva_documento(R['rec'])
        R.update(receita_anual=receita_anual, fundo_reserva_anual=fundo_reserva_anual)
    if receita_anual is None:
        receita_anual, fundo_reserva_anual = _receita_fundo_do_balanual(R.get('bal'))

    for chave in ('prov_laudo', 'prov_incendio'):  # caches antigos; provisão não existe mais
        R.pop(chave, None)
    R.update({'linhas': linhas, 'desconsideracoes': desconsider, 'alertas_r6': alertas_r6,
              'base_total': base_total, 'subtotal': subtotal,
              'total_previsto': total_previsto,
              'inflacao_pct': inflacao_pct,
              'cenarios': calcular_cenarios(receita_anual, fundo_reserva_anual, total_previsto,
                                            [],
                                            receitas_ordinarias(bal, R.get('rec')))})
    return R


# ---------------------------------------------------------------------------
def gerar_xlsx(folder, out_path=None):
    nome = os.path.basename(folder.rstrip('/'))
    R = analisar(folder)
    bal, des = R['bal'], R['des']
    wb = openpyxl.Workbook()

    # ============== ABA RESUMO ==============
    ws = wb.active; ws.title = 'Resumo'
    ws['A1'] = f'PREVISAO ORCAMENTARIA AUTOMATICA — {nome}'
    ws['A1'].font = Font(bold=True, size=14)
    p = des['periodo']
    ws['A2'] = f"Base: 12 meses de {p[0]} a {p[1]}  |  gerado em {datetime.date.today()}"
    rows = [
        ('Despesa total do periodo (Valor Transportado)', R['base_total']),
        ('(-) Desconsideracoes — Obras/Benfeitorias (R1)', -R['desconsideracoes']),
        ('(-) Deducoes pontuais/extraordinarias (R2,R3,R4,R5)',
         -(sum(l['deducao'] for l in R['linhas']) - R['desconsideracoes'])),
        ('(=) SUBTOTAL base recorrente ajustada', R['subtotal']),
        (f'(+) Inflacao {INFLACAO:.0%} (R7)', R['subtotal'] * INFLACAO),
        ('(=) PREVISAO ANUAL DE DESPESAS', R['total_previsto']),
        ('Media mensal original', R['base_total'] / 12),
        ('Media mensal ajustada', R['subtotal'] / 12),
        ('MEDIA MENSAL PREVISTA (c/ reajuste)', R['total_previsto'] / 12),
        ('Receita anual do periodo', bal['total_receitas'] or 0),
        ('Receita media mensal', (bal['total_receitas'] or 0) / 12),
    ]
    r = 4
    for label, val in rows:
        ws.cell(r, 1, label).border = BORDER
        c = ws.cell(r, 2, round(val, 2)); c.number_format = MONEY; c.border = BORDER
        if label.startswith('(='):
            ws.cell(r, 1).font = Font(bold=True); c.font = Font(bold=True)
            ws.cell(r, 1).fill = SUB_FILL; c.fill = SUB_FILL
        r += 1
    if R['inad']:
        r += 1
        ws.cell(r, 1, 'INADIMPLENCIA — abate da receita (nao e despesa)').font = Font(bold=True)
        r += 1
        inad = R['inad']
        misto_inad = inad.get('regra') in REGRAS_INAD_2_MESES
        for label, val, critica in [
            (f'Total considerado: {_criterio_2_meses(inad)}' if misto_inad else 'Total em aberto (todos os devedores)', inad['total'], False),
            (f'{_criterio_2_meses(inad).capitalize() if misto_inad else "Critica (>= 3 meses)"} — {inad["unidades_criticas"]} unidade(s)', inad['critica'], True),
            ('Fora do período considerado' if misto_inad else 'Recente (< 3 meses) — nao abate receita', inad['recente'], False),
            ('(-) Impacto mensal na receita prevista (taxa das unidades criticas)',
             inad['impacto_mensal_receita'], True),
        ]:
            ws.cell(r, 1, label).border = BORDER
            c = ws.cell(r, 2, round(val, 2)); c.number_format = MONEY; c.border = BORDER
            if critica:
                ws.cell(r, 1).fill = WARN_FILL; c.fill = WARN_FILL
            r += 1
        rec_ajustada = (bal['total_receitas'] or 0) / 12 - inad['impacto_mensal_receita']
        ws.cell(r, 1, 'Receita mensal liquida (descontada inadimplencia critica)').font = Font(bold=True)
        c = ws.cell(r, 2, round(rec_ajustada, 2)); c.number_format = MONEY; c.font = Font(bold=True)
        c.fill = (WARN_FILL if rec_ajustada < R['total_previsto'] / 12 else OK_FILL)
        r += 1
        ws.cell(r, 1, f"Data-base {'Alma' if misto_inad else 'inad01'}: {inad['data_base']}")
    ws.column_dimensions['A'].width = 52; ws.column_dimensions['B'].width = 16

    # ============== ABA CONTAS (auto) ==============
    ws = wb.create_sheet('CONTAS (auto)')
    _ws_header(ws, 1, ['Grupo', 'Classe', 'Base 12m (D)', 'Deducao sugerida (E)',
                       'Previsao (D-E)', 'Meses c/ gasto', 'Regra aplicada'],
               [26, 36, 14, 16, 14, 9, 52])
    r = 2
    for l in R['linhas']:
        ws.cell(r, 1, l['grupo']).border = BORDER
        ws.cell(r, 2, l['classe']).border = BORDER
        for j, v in ((3, l['base']), (4, l['deducao']), (5, l['final'])):
            c = ws.cell(r, j, round(v, 2)); c.number_format = MONEY; c.border = BORDER
        ws.cell(r, 6, l['n_meses']).border = BORDER
        ws.cell(r, 7, l['regra']).border = BORDER
        if l['deducao'] > 0.005:
            for j in range(1, 8):
                ws.cell(r, j).fill = WARN_FILL if l['final'] > 0 else EXTRA_FILL
        r += 1
    ws.cell(r, 2, 'SUBTOTAL').font = Font(bold=True)
    c = ws.cell(r, 5, round(R['subtotal'], 2)); c.number_format = MONEY; c.font = Font(bold=True)
    for j in range(1, 8): ws.cell(r, j).fill = SUB_FILL

    # ============== ABA PREVISAO (auto) — formato do relatorio final ==============
    ws = wb.create_sheet('PREVISAO (auto)')
    ws['A1'] = f'PREVISAO ORCAMENTARIA — {nome}'
    ws['A1'].font = Font(bold=True, size=13)
    # receitas
    rec_media = (bal['total_receitas'] or 0) / 12
    ws['A3'] = 'RECEITAS'; ws['A3'].font = Font(bold=True); ws['A3'].fill = SUB_FILL
    ws['B3'] = 'VALOR MENSAL'; ws['B3'].font = Font(bold=True); ws['B3'].fill = SUB_FILL
    r = 4
    for ln in bal['receitas']:
        ws.cell(r, 1, ln['classe'])
        c = ws.cell(r, 2, round(ln['total'] / 12, 2)); c.number_format = MONEY
        r += 1
    ws.cell(r, 1, 'TOTAL').font = Font(bold=True)
    c = ws.cell(r, 2, round(rec_media, 2)); c.number_format = MONEY; c.font = Font(bold=True)
    r += 2
    ws.cell(r, 1, 'DESPESAS').font = Font(bold=True); ws.cell(r, 1).fill = SUB_FILL
    ws.cell(r, 2, 'VALOR ANUAL').font = Font(bold=True); ws.cell(r, 2).fill = SUB_FILL
    ws.cell(r, 3, 'VALOR MENSAL').font = Font(bold=True); ws.cell(r, 3).fill = SUB_FILL
    r += 1
    # agrupar previsao final por grupo
    por_grupo = defaultdict(float)
    for l in R['linhas']:
        por_grupo[l['grupo']] += l['final']
    for g, v in por_grupo.items():
        if abs(v) < 0.005: continue
        ws.cell(r, 1, g)
        c = ws.cell(r, 2, round(v, 2)); c.number_format = MONEY
        c = ws.cell(r, 3, round(v / 12, 2)); c.number_format = MONEY
        r += 1
    ws.cell(r, 1, 'SUBTOTAL').font = Font(bold=True)
    c = ws.cell(r, 2, round(R['subtotal'], 2)); c.number_format = MONEY; c.font = Font(bold=True)
    r += 1
    ws.cell(r, 1, f'PREVISAO DE INFLACAO — {INFLACAO:.0%}')
    c = ws.cell(r, 2, round(R['subtotal'] * INFLACAO, 2)); c.number_format = MONEY
    r += 1
    ws.cell(r, 1, 'TOTAL').font = Font(bold=True); ws.cell(r, 1).fill = SUB_FILL
    c = ws.cell(r, 2, round(R['total_previsto'], 2)); c.number_format = MONEY
    c.font = Font(bold=True); c.fill = SUB_FILL
    c = ws.cell(r, 3, round(R['total_previsto'] / 12, 2)); c.number_format = MONEY
    c.font = Font(bold=True); c.fill = SUB_FILL
    r += 2
    ws.cell(r, 1, 'Taxa condominial mensal necessaria (despesa prevista / 12):').font = Font(bold=True)
    c = ws.cell(r, 2, round(R['total_previsto'] / 12, 2)); c.number_format = MONEY; c.font = Font(bold=True)
    r += 1
    ws.cell(r, 1, 'Receita mensal atual (media do periodo):')
    c = ws.cell(r, 2, round(rec_media, 2)); c.number_format = MONEY
    r += 1
    dif = R['total_previsto'] / 12 - rec_media
    ws.cell(r, 1, 'Ajuste mensal necessario (+ aumenta taxa / - sobra):').font = Font(bold=True)
    c = ws.cell(r, 2, round(dif, 2)); c.number_format = MONEY; c.font = Font(bold=True)
    c.fill = WARN_FILL if dif > 0 else OK_FILL
    ws.column_dimensions['A'].width = 46
    for col in 'BC': ws.column_dimensions[col].width = 15

    # ============== ABA BASE DESBAI CLASSIFICADA ==============
    ws = wb.create_sheet('Base_Desbai_Classificada')
    _ws_header(ws, 1, ['Grupo', 'Classe', 'Data Pgto', 'Fornecedor/Historico',
                       'Valor Pago', 'Categoria', 'Motivo'],
               [24, 30, 11, 46, 12, 14, 50])
    r = 2
    for it in des['itens']:
        ws.cell(r, 1, it['grupo']).border = BORDER
        ws.cell(r, 2, it['classe']).border = BORDER
        ws.cell(r, 3, str(it['data'] or '')).border = BORDER
        ws.cell(r, 4, it['descricao'][:120]).border = BORDER
        c = ws.cell(r, 5, it['valor_pago']); c.number_format = MONEY; c.border = BORDER
        ws.cell(r, 6, it['cat']).border = BORDER
        ws.cell(r, 7, it['motivo']).border = BORDER
        if it['cat'] == 'Extraordinaria':
            for j in range(1, 8): ws.cell(r, j).fill = EXTRA_FILL
        elif it['cat'] == 'Revisar':
            for j in range(1, 8): ws.cell(r, j).fill = WARN_FILL
        r += 1

    # ============== ABAS EXTRAORDINARIAS / REVISAR (com sugestao da IA) ==============
    # sugestoes_ia ja foi calculado em analisar() e aplicado nos itens.
    # Aqui usamos para exibir a justificativa nos itens que continuam "Revisar".
    sugestoes_ia = R.get('sugestoes_ia') or {}
    for aba, cat in (('Extraordinarias', 'Extraordinaria'), ('Revisar', 'Revisar')):
        ws = wb.create_sheet(aba)
        heads = ['Grupo', 'Classe', 'Data', 'Fornecedor/Historico', 'Valor', 'Motivo']
        widths = [24, 30, 11, 46, 12, 52]
        if cat == 'Revisar':
            heads += ['Sugestao IA', 'Justificativa IA']
            widths += [14, 44]
        _ws_header(ws, 1, heads, widths)
        r = 2; tot = 0.0
        for idx, it in enumerate(des['itens']):
            if it['cat'] != cat: continue
            ws.cell(r, 1, it['grupo']).border = BORDER
            ws.cell(r, 2, it['classe']).border = BORDER
            ws.cell(r, 3, str(it['data'] or '')).border = BORDER
            ws.cell(r, 4, it['descricao'][:120]).border = BORDER
            c = ws.cell(r, 5, it['valor_pago']); c.number_format = MONEY; c.border = BORDER
            ws.cell(r, 6, it['motivo']).border = BORDER
            if cat == 'Revisar':
                sug, just = sugestoes_ia.get(idx, ('', ''))
                cs = ws.cell(r, 7, sug); cs.border = BORDER
                ws.cell(r, 8, just).border = BORDER
                if sug == 'Extraordinaria':
                    cs.fill = EXTRA_FILL
                elif sug == 'Recorrente':
                    cs.fill = OK_FILL
            tot += it['valor_pago']; r += 1
        ws.cell(r, 4, 'TOTAL').font = Font(bold=True)
        c = ws.cell(r, 5, round(tot, 2)); c.number_format = MONEY; c.font = Font(bold=True)
        if cat == 'Revisar':
            r += 2
            ws.cell(r, 4, 'Itens acima necessitam revisao humana. '
                          'Os demais ja foram incorporados ao calculo pelo modulo de IA.').font = Font(italic=True)

    # ============== ABA COMPARATIVO RELATORIOS ==============
    ws = wb.create_sheet('Comparativo_Relatorios')
    _ws_header(ws, 1, ['Relatorio', 'Total Despesas', 'Diferenca vs desbai06', 'Status'],
               [30, 16, 18, 24])
    base = des['grand_total'] or 0
    for r, (nm_, v) in enumerate([('desbai06 (analitico)', base),
                                  ('balanual (demonstrativo)', bal['total_despesas'] or 0),
                                  ('dessin02 (sintetico)', R['sin']['grand_total'] or 0)], 2):
        ws.cell(r, 1, nm_).border = BORDER
        c = ws.cell(r, 2, round(v, 2)); c.number_format = MONEY; c.border = BORDER
        d = v - base
        c = ws.cell(r, 3, round(d, 2)); c.number_format = MONEY; c.border = BORDER
        ok = abs(d) < max(50, base * 0.001)
        st = ws.cell(r, 4, 'OK' if ok else 'VERIFICAR (juros/estornos?)')
        st.border = BORDER; st.fill = OK_FILL if ok else WARN_FILL

    # ============== ABA INADIMPLENCIA ==============
    ws = wb.create_sheet('Inadimplencia')
    if R['inad']:
        misto_inad = R['inad'].get('regra') in REGRAS_INAD_2_MESES
        criterio = _criterio_2_meses(R['inad']).capitalize() if misto_inad else 'Critica = vencido ha mais de 3 meses'
        ws['A1'] = f"Data-base: {R['inad']['data_base']}  |  {criterio}"
        ws['A1'].font = Font(bold=True)
        _ws_header(ws, 3, ['Unidade/Devedor', 'Classe', 'Mes Ref', 'Vencimento',
                           'Valor', 'Meses de atraso', 'Criticidade'],
                   [34, 20, 10, 12, 12, 14, 14])
        r = 4
        for i in sorted(R['inad']['itens'], key=lambda x: -(x['meses_atraso'] or 0)):
            ws.cell(r, 1, i['unidade']).border = BORDER
            ws.cell(r, 2, i['classe']).border = BORDER
            ws.cell(r, 3, i['mes_ref']).border = BORDER
            ws.cell(r, 4, str(i['vencimento'] or '')).border = BORDER
            c = ws.cell(r, 5, i['valor']); c.number_format = MONEY; c.border = BORDER
            ws.cell(r, 6, i['meses_atraso']).border = BORDER
            crit = bool(i.get('critica')) if misto_inad else (i['meses_atraso'] or 0) >= 3
            cc = ws.cell(r, 7, 'Considerada (Alma)' if misto_inad and crit else ('CRITICA (>= 3 meses)' if crit else 'recente (< 3 meses)'))
            cc.border = BORDER
            if crit:
                for j in range(1, 8): ws.cell(r, j).fill = WARN_FILL
            r += 1
        r += 1
        inad = R['inad']
        for label, val in [('Inadimplencia total', inad['total']),
                           ('Três meses anteriores (Alma)' if misto_inad else 'Critica (>= 3 meses)', inad['critica']),
                           ('Fora do período considerado' if misto_inad else 'Recente (< 3 meses) — nao abate receita', inad['recente']),
                           (f'Impacto mensal na receita ({inad["unidades_criticas"]} unidade(s) critica(s))',
                            inad['impacto_mensal_receita'])]:
            ws.cell(r, 4, label).font = Font(bold=True)
            c = ws.cell(r, 5, round(val, 2)); c.number_format = MONEY; c.font = Font(bold=True)
            r += 1
    else:
        ws['A1'] = 'Sem relatorio inad01.xls nesta pasta ou sem inadimplencia na data da previsao.'

    # ============== ABA FLUXO DE CAIXA ==============
    ws = wb.create_sheet('Fluxo_Caixa')
    meses = bal['meses']
    _ws_header(ws, 1, ['Mes'] + meses + ['Total'], [22] + [11] * (len(meses) + 1))
    rec_m = [sum(l['monthly'][i] for l in bal['receitas']) for i in range(len(meses))]
    dsp_m = [sum(l['monthly'][i] for l in bal['despesas']) for i in range(len(meses))]
    for r, (nm_, vals) in enumerate([('Receitas', rec_m), ('Despesas', dsp_m),
                                     ('Resultado', [a - b for a, b in zip(rec_m, dsp_m)])], 2):
        ws.cell(r, 1, nm_).border = BORDER; ws.cell(r, 1).font = Font(bold=True)
        for j, v in enumerate(vals, 2):
            c = ws.cell(r, j, round(v, 2)); c.number_format = MONEY; c.border = BORDER
            if nm_ == 'Resultado' and v < 0: c.fill = WARN_FILL
        c = ws.cell(r, len(meses) + 2, round(sum(vals), 2))
        c.number_format = MONEY; c.font = Font(bold=True); c.border = BORDER
    r = 6
    ws.cell(r, 1, 'Saldo inicial do periodo:').font = Font(bold=True)
    c = ws.cell(r, 2, bal['saldo_inicial']); c.number_format = MONEY
    ws.cell(r + 1, 1, 'Saldo final do periodo:').font = Font(bold=True)
    c = ws.cell(r + 1, 2, bal['saldo_final']); c.number_format = MONEY

    # ============== ABA COMPARACAO PREVISAO MANUAL ==============
    ws = wb.create_sheet('Comparacao_Previsao_Manual')
    if R['manual']:
        cf = R['manual']['confronto']
        _ws_header(ws, 1, ['Metrica', 'Manual (Previsao.xlsx)', 'Automatico', 'Diferenca'],
                   [42, 18, 18, 14])
        man_sub = cf.get('subtotal atual') or cf.get('subtotal inicial') or 0
        pares = [('Valor Transportado (base)', cf.get('valor transportado', 0), R['base_total']),
                 ('Desconsideracoes (obras)', cf.get('desconsiderações', cf.get('desconsideracoes', 0)), R['desconsideracoes']),
                 ('Subtotal ajustado', man_sub, R['subtotal']),
                 (f'Total com inflacao {INFLACAO:.0%}', man_sub * (1 + INFLACAO), R['total_previsto'])]
        for r, (label, m, a) in enumerate(pares, 2):
            ws.cell(r, 1, label).border = BORDER
            c = ws.cell(r, 2, round(m, 2)); c.number_format = MONEY; c.border = BORDER
            c = ws.cell(r, 3, round(a, 2)); c.number_format = MONEY; c.border = BORDER
            d = a - m
            c = ws.cell(r, 4, round(d, 2)); c.number_format = MONEY; c.border = BORDER
            c.fill = OK_FILL if (abs(d) <= max(0.02 * max(abs(m), 1), 50)) else WARN_FILL
        # contas com ajuste manual vs deducao automatica
        r = len(pares) + 3
        ws.cell(r, 1, 'CONTAS COM AJUSTE MANUAL (col E do seu arquivo) vs DEDUCAO AUTOMATICA').font = Font(bold=True)
        r += 1
        _ws_header(ws, r, ['Conta', 'Base (D)', 'Ajuste manual (E)', 'Deducao automatica', 'Dif'],
                   [42, 14, 16, 17, 12])
        r += 1
        ded_auto = {_norm(l['classe']): l['deducao'] for l in R['linhas']}
        for ct in R['manual']['contas']:
            if ct['ajuste'] is None or abs(ct['ajuste']) < 0.005: continue
            da = ded_auto.get(_norm(ct['nome']), None)
            ws.cell(r, 1, f"{ct['codigo']} {ct['nome']}").border = BORDER
            c = ws.cell(r, 2, ct['base']); c.number_format = MONEY; c.border = BORDER
            c = ws.cell(r, 3, ct['ajuste']); c.number_format = MONEY; c.border = BORDER
            if da is not None:
                c = ws.cell(r, 4, round(da, 2)); c.number_format = MONEY; c.border = BORDER
                c = ws.cell(r, 5, round(da - ct['ajuste'], 2)); c.number_format = MONEY; c.border = BORDER
            else:
                ws.cell(r, 4, '—').border = BORDER; ws.cell(r, 5, '').border = BORDER
            r += 1
    else:
        ws['A1'] = 'Sem planilha Previsao manual nesta pasta para comparar.'

    # ============== ABA PARECER IA ==============
    parecer = ia_parecer(R, nome)
    if parecer:
        ws = wb.create_sheet('Parecer IA')
        ws.column_dimensions['A'].width = 110
        ws['A1'] = f'PARECER EXECUTIVO (gerado por IA — {_ia_modelo()})'
        ws['A1'].font = Font(bold=True, size=12)
        ws['A2'] = 'Revisao humana recomendada. Os numeros vem do calculo deterministico das abas anteriores.'
        ws['A2'].font = Font(italic=True, color='808080')
        r = 4
        import textwrap
        for par in parecer.split('\n'):
            if not par.strip():
                r += 1
                continue
            for line in textwrap.wrap(par.strip(), width=110) or ['']:
                ws.cell(r, 1, line)
                r += 1

    # ============== ABA CRITERIOS ==============
    ws = wb.create_sheet('Criterios')
    ws.column_dimensions['A'].width = 110
    doc = CRITERIOS.strip().split('\n')
    for r, line in enumerate(doc, 1):
        ws.cell(r, 1, line)
        if line.strip().startswith('R'):
            ws.cell(r, 1).font = Font(bold=True)
    rr = len(doc) + 2
    ws.cell(rr, 1, 'CAMADA DE IA: itens "Revisar" recebem sugestao automatica (aba Revisar, colunas '
                   'Sugestao IA/Justificativa) e um parecer executivo e gerado (aba Parecer IA). '
                   'A IA nao altera os numeros — decisao final e humana.').font = Font(bold=True)

    if out_path is None:
        out_path = os.path.join(folder, f'Previsao AUTO - {nome}.xlsx')
    wb.save(out_path)
    return out_path, R




# ===================== MODO INTERATIVO =====================
def _limpa_caminho(s):
    s = s.strip().strip('"').strip("'")
    # caminhos arrastados no Terminal vem com espacos escapados (\ )
    try:
        parts = shlex.split(s)
        if parts:
            s = ' '.join(parts) if len(parts) > 1 and not os.path.exists(parts[0]) else parts[0]
    except ValueError:
        pass
    return os.path.expanduser(s.rstrip('/'))


def _valida_pasta(pasta):
    if not os.path.isdir(pasta):
        return None, f"'{pasta}' nao e uma pasta."
    tem_desbai = glob.glob(os.path.join(pasta, 'desbai*.xls'))
    tem_bal = glob.glob(os.path.join(pasta, 'balanual*.xls'))
    if tem_desbai and tem_bal:
        return [pasta], None
    # talvez seja uma pasta-mae com varias subpastas de condominio
    subs = []
    for d in sorted(glob.glob(os.path.join(pasta, '*'))):
        if os.path.isdir(d) and glob.glob(os.path.join(d, 'desbai*.xls')) and glob.glob(os.path.join(d, 'balanual*.xls')):
            subs.append(d)
        # nivel 2 (Condominio/Condominio ANO)
        for d2 in sorted(glob.glob(os.path.join(d, '*'))):
            if os.path.isdir(d2) and glob.glob(os.path.join(d2, 'desbai*.xls')) and glob.glob(os.path.join(d2, 'balanual*.xls')):
                subs.append(d2)
    if subs:
        return subs, None
    return None, ("Nao encontrei balanual.xls + desbai06.xls nessa pasta "
                  "(nem em subpastas). Confira se exportou os relatorios.")


def processar(pasta):
    logger.info('📂 Processando: %s', pasta)
    try:
        out, R = gerar_xlsx(pasta)
    except Exception as e:
        logger.error('Erro: %s', e)
        return
    logger.info('✅ Gerado: %s', out)
    logger.info('Despesa 12m: R$ %.2f', R['base_total'])
    logger.info('Base recorrente ajustada: R$ %.2f', R['subtotal'])
    logger.info('Previsao anual (+%.0f%%): R$ %.2f   |   mensal: R$ %.2f',
                INFLACAO * 100, R['total_previsto'], R['total_previsto'] / 12)
    if R['inad'] and R['inad']['critica'] > 0.005:
        logger.warning('Inadimplencia critica (>=3 meses): R$ %.2f  |  impacto mensal na receita: -R$ %.2f',
                       R['inad']['critica'], R['inad']['impacto_mensal_receita'])
    if R['manual']:
        cf = R['manual']['confronto']
        man = cf.get('subtotal atual') or cf.get('subtotal inicial') or 0
        if man:
            d = R['subtotal'] - man
            logger.info('Comparacao c/ previsao manual: R$ %.2f  (dif %+.2f = %+.1f%%)',
                        man, d, 100 * d / man)


def main():
    logger.info('%s', '=' * 62)
    logger.info('  PREVISAO ORCAMENTARIA DE CONDOMINIOS  (Condominio21)')
    logger.info('%s', '=' * 62)
    if _ia_disponivel():
        logger.info('🤖 IA ativa (%s: %s) — sugestoes + parecer executivo', _ia_provedor(), _ia_modelo())
    else:
        logger.info('ℹ️  IA desligada — para ativar, crie chave_claude.txt OU chave_openai.txt')
        logger.info('     (ao lado deste programa), ou defina ANTHROPIC_API_KEY / OPENAI_API_KEY.')
    if len(sys.argv) > 1:
        entrada = ' '.join(sys.argv[1:])
    else:
        logger.info('Arraste a pasta do condominio para esta janela e de Enter')
        logger.info('(pode ser a pasta de um condominio/ano, ou uma pasta-mae com varios):')
        try:
            entrada = input('Pasta: ')
        except (EOFError, KeyboardInterrupt):
            logger.info('Cancelado.'); return
    pasta = _limpa_caminho(entrada)
    pastas, erro = _valida_pasta(pasta)
    if erro:
        logger.error(erro)
        sys.exit(1)
    if len(pastas) > 1:
        logger.info('Encontrei %d pastas de condominio:', len(pastas))
        for p in pastas:
            logger.info('   • %s', os.path.relpath(p, pasta))
        try:
            ok = input('\nProcessar todas? (s/n) ')
        except (EOFError, KeyboardInterrupt):
            return
        if ok.strip().lower() not in ('s', 'sim', 'y', ''):
            return
    for p in pastas:
        processar(p)
    logger.info('Concluido. Os arquivos "Previsao AUTO - *.xlsx" estao junto de cada pasta.')


if __name__ == '__main__':
    main()
