#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PREVISAO ORCAMENTARIA — Backend Web (FastAPI)

Fluxo human-in-the-loop:
  1. POST /api/sessao            — upload dos 4 relatorios -> analise (regras + IA)
  2. GET  /api/sessao/{id}       — estado da sessao (itens p/ revisao)
  3. POST /api/sessao/{id}/relatorio-pdf — decisoes humanas -> PDF final

Dev:  uvicorn main:app --reload --port 8000
Prod: ver Dockerfile na raiz do projeto.
"""
import os
import re
import sys
import json
import uuid
import asyncio
import copy
import threading
import tempfile
import datetime
import logging
import time
from collections import defaultdict
from typing import Literal

from fastapi import FastAPI, UploadFile, File, HTTPException, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

import db
import previsao as core
from relatorio_pdf import gerar_relatorio_pdf
from relatorio_docx import gerar_relatorio_docx
from relatorio_xlsx import gerar_relatorio_xlsx

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

app = FastAPI(title='Previsao Orcamentaria', version='2.0')


@app.exception_handler(RequestValidationError)
async def tratar_erro_validacao(request: Request, exc: RequestValidationError):
    """Expõe validações de formulário de forma legível e auditável.

    Sem este handler, o FastAPI devolve ``detail`` como lista de objetos. O
    frontend antigo acabava renderizando essa lista como ``[object Object]``,
    escondendo o campo que impediu o upload.
    """
    nomes_campos = {
        'nome_condominio': 'nome do condomínio',
        'ano_previsao': 'ano da previsão',
        'tem_fundo_reserva': 'opção de fundo de reserva',
        'balanual': 'arquivo balanual.xls',
        'desbai': 'arquivo desbai06.xls',
        'dessin': 'arquivo dessin02.xls',
        'inad': 'arquivo inad01.xls',
    }
    mensagens = []
    for erro in exc.errors():
        loc = erro.get('loc', ())
        campo = next((str(parte) for parte in reversed(loc) if parte != 'body'), '')
        nome = nomes_campos.get(campo, campo or 'formulário')
        tipo = erro.get('type', '')
        if tipo == 'missing':
            mensagens.append(f'Campo obrigatório ausente: {nome}.')
        elif tipo in {'int_parsing', 'int_type'}:
            mensagens.append(f'Informe um número válido para {nome}.')
        elif tipo in {'greater_than_equal', 'less_than_equal'}:
            mensagens.append(f'O valor informado para {nome} está fora do intervalo permitido.')
        else:
            mensagens.append(f'{nome}: {erro.get("msg", "valor inválido")}.')

    detalhe = ' '.join(dict.fromkeys(mensagens)) or 'Dados do formulário inválidos.'
    logger.warning('Validação recusada em %s: %s | detalhes=%s', request.url.path, detalhe, exc.errors())
    return JSONResponse(status_code=422, content={'detail': detalhe})

_cors_origins = os.environ.get('CORS_ORIGINS', '*').split(',')
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _cors_origins if o.strip()] or ['*'],
    allow_methods=['*'],
    allow_headers=['*'],
)

ARQUIVOS_ESPERADOS = {
    'balanual': 'balanual.xls',
    'desbai': 'desbai06.xls',
    'dessin': 'dessin02.xls',
    'inad': 'inad01.xls',
    'rec': 'rec02.xls',
    'alma_bal': 'alma_bal.pdf',
    'alma_fin': 'alma_fin.xlsx',
    'alma_rec': 'alma_rec.pdf',
    'alma_inad': 'alma_inad.pdf',
    'group_bal': 'group_bal.xlsx',
    'group_des': 'group_des.xlsx',
    'group_rec': 'group_rec.xlsx',
    'group_inad': 'group_inad.xlsx',
}


def _restaurar_arquivos(row, tmpdir):
    config = json.loads(row.get('config_importacao') or '{}')
    filenames = dict(ARQUIVOS_ESPERADOS)
    if config.get('origem_sistema') == 'group' and not config.get('sistemas'):
        from parsers_group import FILES
        filenames.update(FILES)
    for campo, filename in filenames.items():
        content = row.get(db.COLUNAS_ARQUIVOS[campo])
        if content:
            with open(os.path.join(tmpdir, filename), 'wb') as output:
                output.write(content)
    if row.get('config_importacao'):
        with open(os.path.join(tmpdir, 'importacao.json'), 'w', encoding='utf-8') as output:
            output.write(row['config_importacao'])


# ---------------------------------------------------------------------------
# Helpers de sessao  (persistencia via MySQL)
# ---------------------------------------------------------------------------

def _carregar_estado(sid):
    """Carrega o estado JSON da sessao do MySQL."""
    row = db.carregar_sessao(sid)
    if not row or not row.get('estado_json'):
        raise HTTPException(404, 'Sessao nao encontrada')
    return json.loads(row['estado_json'])


def _chave_mes(mes_ref):
    """MM/AAAA → (AAAA, MM) para ordenar competências."""
    partes = str(mes_ref or '').split('/')
    return (partes[1], partes[0]) if len(partes) == 2 else ('', '')


def _json_dumps(obj):
    """Serializa objeto para JSON, convertendo chaves tupla em string."""
    def _converter(o):
        if isinstance(o, dict):
            return {str(k) if isinstance(k, tuple) else k: _converter(v) for k, v in o.items()}
        if isinstance(o, list):
            return [_converter(v) for v in o]
        if isinstance(o, tuple):
            return str(o)
        return o
    return json.dumps(_converter(obj), ensure_ascii=False, default=str)


def _json_loads(s):
    """Carrega JSON, convertendo chaves que parecem tuplas de volta para tupla."""
    import ast
    def _converter(o):
        if isinstance(o, dict):
            result = {}
            for k, v in o.items():
                if isinstance(k, str) and k.startswith('(') and k.endswith(')'):
                    try:
                        k = ast.literal_eval(k)
                    except (ValueError, SyntaxError):
                        pass
                result[k] = _converter(v)
            return result
        if isinstance(o, list):
            return [_converter(v) for v in o]
        return o
    return _converter(json.loads(s))


def _obter_R(sid):
    """Retorna o cache de analise (R) do MySQL; fallback para core.analisar()."""
    row = db.carregar_sessao(sid)
    if row is None:
        raise HTTPException(404, 'Sessao nao encontrada')
    if row.get('cache_analise'):
        try:
            return _json_loads(row['cache_analise'])
        except (json.JSONDecodeError, TypeError):
            pass
    # Fallback: reconstituir arquivos do MySQL e re-analisar
    with tempfile.TemporaryDirectory() as tmpdir:
        _restaurar_arquivos(row, tmpdir)
        R = core.analisar(tmpdir)
        db.salvar_cache_analise(sid, _json_dumps(R))
        return R


def _decisao_payload(decisoes, item_id):
    raw = decisoes.get(str(item_id))
    if isinstance(raw, dict):
        return raw.get('decisao'), (raw.get('valor'), raw.get('valor_base')), raw.get('nota')
    return raw, (None, None), None


def _aplicar_decisao_editavel(item, decisao, valor, nota, permitidas):
    """valor = (valor na tela, valor original que a tela recebeu).

    Só grava `valor_editado` quando difere do original. Se a tela tinha outra versão
    do item (aba aberta antes da reanálise), o valor dela é ignorado: na Prainha
    (05/11/2026) uma aba velha gravou 764,03 (só a taxa) por cima de 840,43
    (taxa + fundo) e o abatimento saiu menor."""
    if decisao in permitidas:
        item['decisao'] = decisao
    valor, base = valor if isinstance(valor, tuple) else (valor, None)
    if valor is None or valor == '':
        pass
    else:
        try:
            valor = round(float(valor), 2)
            original = round(float(item.get('valor') or 0), 2)
            base = None if base in (None, '') else round(float(base), 2)
        except (TypeError, ValueError):
            valor = None
        if valor is not None and (base is None or abs(base - original) <= 0.005):
            if abs(valor - original) <= 0.005:
                item.pop('valor_editado', None)
            else:
                item['valor_editado'] = valor
    if nota is not None:
        item['nota'] = str(nota).strip()[:1000]


def _valor_revisado(item):
    try:
        return float(item.get('valor_editado', item.get('valor', 0)) or 0)
    except (TypeError, ValueError):
        return float(item.get('valor', 0) or 0)


# Traduz o motivo tecnico (vindo de classify()/outliers/IA) em motivos curtos
# e objetivos, na ordem em que fazem sentido para leitura. Cada regra devolve
# no maximo 1 frase; a primeira que bater e usada.
_MOTIVOS_PADROES = [
    (re.compile(r'obras?|benfeitoria', re.I), 'é uma obra ou reforma'),
    (re.compile(r'rescis|indeniza', re.I), 'é rescisão ou indenização de funcionário'),
    (re.compile(r'reparo|conserto', re.I), 'foi um conserto pontual, fora da rotina'),
    (re.compile(r'outlier|\bmad\b', re.I), 'o valor ficou bem acima do normal para essa conta'),
    (re.compile(r'valor alto', re.I), 'o valor ficou bem mais alto que o de costume'),
    (re.compile(r'capital', re.I), 'a descrição indica gasto de obra/capital'),
    (re.compile(r'sem regra explicita', re.I), 'não segue um padrão claro nas contas do condomínio'),
    (re.compile(r'periodic|ambigu', re.I), 'pode ou não se repetir — fica em revisão'),
    (re.compile(r'recorrente', re.I), 'é um gasto do dia a dia do condomínio'),
]


def _motivos_legiveis(motivo, n_meses):
    """Extrai motivos curtos e objetivos a partir do texto tecnico do motor.
    Sempre retorna pelo menos 1 item (fallback por frequencia ou generico)."""
    motivos = []
    texto = str(motivo or '')
    if texto.startswith('IA:'):
        texto_ia = texto[3:].strip()
        if texto_ia:
            motivos.append(texto_ia.rstrip('.'))
    else:
        for padrao, frase in _MOTIVOS_PADROES:
            if padrao.search(texto):
                motivos.append(frase)
                break
    if n_meses is not None and n_meses <= 2 and not any('rotina' in m or 'repetir' in m for m in motivos):
        motivos.append(f'só apareceu em {n_meses} de 12 meses')
    if not motivos:
        motivos.append('identificado pela análise como fora do padrão de gasto recorrente')
    return motivos


def _explicacao_deterministica_despesa(item):
    decisao = item.get('decisao')
    motivos = _motivos_legiveis(item.get('motivo'), item.get('n_meses'))
    if decisao == 'aprovada':
        resumo = f"Removido por motivo{'s' if len(motivos) > 1 else ''} de: {', '.join(motivos)}."
    elif decisao == 'reprovada':
        resumo = f"Mantido por motivo{'s' if len(motivos) > 1 else ''} de: {', '.join(motivos)}."
    else:
        resumo = 'Item aguardando decisão humana.'
    evidencias = []
    origem = item.get('origem')
    if origem:
        evidencias.append(f'Origem da classificação: {origem}.')
    if item.get('n_meses') is not None:
        evidencias.append(f'Frequência observada: {item.get("n_meses")}/12 meses.')
    if item.get('motivo'):
        evidencias.append(f'Motivo técnico: {item.get("motivo")}.')
    if item.get('nota'):
        evidencias.append(f'Nota humana: {item.get("nota")}.')
    return {'resumo': resumo, 'evidencias': evidencias}


def _explicacao_deterministica_inad(item):
    if item.get('regra_inad') == 'misto_ultimos_2_meses_alma':
        return {'resumo': 'Parcela em aberto nos três meses anteriores ao relatório Almah. O abatimento considera uma taxa mensal da unidade.',
                'evidencias': ['Posição atual Almah; histórico Condo21 não é somado.',
                               f"Última parcela: {item.get('mes_ref', '')}."]}
    if item.get('regra_inad') == 'group_ultimos_2_meses':
        return {'resumo': 'Boletos em aberto nos três meses anteriores ao relatório de inadimplência Group. '
                          'O abatimento considera o boleto inteiro da unidade (taxa, fundo e água), sem juros e multa.',
                'evidencias': [f"Último boleto em aberto: {item.get('mes_ref', '')}."]}
    critica = bool(item.get('critica'))
    meses = item.get('meses_atraso', 0)
    if item.get('decisao') == 'abater':
        resumo = (
            f'Abatido da receita por motivo de: {meses} mês(es) consecutivos em atraso, '
            'o que reduz o quanto o condomínio deve efetivamente receber.'
        )
    else:
        resumo = (
            f'Ignorado por motivo de: atraso de {meses} mês(es), abaixo do limite '
            'considerado crítico (3 meses seguidos).'
        )
    evidencias = [
        'Inadimplência crítica (3+ meses seguidos).' if critica else 'Inadimplência recente.',
        f'{meses} mês(es) em atraso.',
    ]
    if item.get('nota'):
        evidencias.append(f'Nota humana: {item.get("nota")}.')
    return {'resumo': resumo, 'evidencias': evidencias}


def _preparar_explicacoes(estado):
    """Prepara explicações locais a partir da análise e das decisões já revistas.

    A exportação não deve esperar uma nova chamada externa de IA.
    """
    despesas = [
        item for item in (estado.get('extraordinarias', []) + estado.get('revisar', []))
        if item.get('decisao') != 'pendente'
    ]
    inad = estado.get('inadimplencia', [])
    for item in despesas:
        item['explicacao'] = _explicacao_deterministica_despesa(item)
    for item in inad:
        item['explicacao'] = _explicacao_deterministica_inad(item)


def _aplicar_decisoes(estado, dec):
    """Aplica as decisoes humanas no estado (in-place)."""
    if dec.itens_manuais is not None:
        estado['itens_manuais'] = [i.model_dump() for i in dec.itens_manuais]
    # Aumento previsto é fixo (core.INFLACAO); o valor do payload é ignorado.
    estado['resumo']['inflacao'] = core.INFLACAO
    if getattr(dec, 'ultimo_reajuste', None) is not None:
        estado['resumo']['ultimo_reajuste'] = dec.ultimo_reajuste or None
    if getattr(dec, 'reajuste_fundo_preservado', None) is not None:
        estado['resumo']['reajuste_fundo_preservado'] = round(float(dec.reajuste_fundo_preservado), 1)
    for item in estado['extraordinarias']:
        d, valor, nota = _decisao_payload(dec.extraordinarias, item['id'])
        _aplicar_decisao_editavel(item, d, valor, nota, ('aprovada', 'reprovada'))
    for item in estado['revisar']:
        d, valor, nota = _decisao_payload(dec.revisar, item['id'])
        _aplicar_decisao_editavel(item, d, valor, nota, ('aprovada', 'reprovada', 'pendente'))
    for item in estado['inadimplencia']:
        d, valor, nota = _decisao_payload(dec.inadimplencia, item['id'])
        _aplicar_decisao_editavel(item, d, valor, nota, ('abater', 'ignorar'))
    for item in estado.get('lancamentos_contas') or []:
        d, _, _ = _decisao_payload(dec.lancamentos, item['id'])
        if d in ('deduzir', 'manter', 'pendente'):
            item['decisao'] = d


def _recalcular_com_decisoes(sid, estado):
    """Recalcula subtotal/total/impacto a partir das decisoes ja no 'estado'.
    Retorna (R2, impacto_receita). Nao gera xlsx."""
    ids_remover = {i['id'] for i in estado['extraordinarias'] if i['decisao'] == 'aprovada'}
    ids_remover |= {i['id'] for i in estado['revisar'] if i['decisao'] == 'aprovada'}
    ids_remover |= {
        i['id'] for i in (estado.get('lancamentos_contas') or [])
        if i.get('decisao') == 'deduzir'
    }

    R = copy.deepcopy(_obter_R(sid))
    R['inflacao_pct'] = core.INFLACAO
    valores_editados = {
        i['id']: _valor_revisado(i)
        for i in (estado['extraordinarias'] + estado['revisar'])
        if 'valor_editado' in i
    }
    for idx, it in enumerate(R['des']['itens']):
        if idx in valores_editados:
            it['valor_pago'] = valores_editados[idx]
            it['valor_lcto'] = valores_editados[idx]
        it['cat'] = 'Extraordinaria' if idx in ids_remover else (
            'Recorrente' if it['cat'] in ('Extraordinaria', 'Revisar') else it['cat'])
    R2 = core.recalcular(R)
    _incluir_itens_manuais(R2, estado.get('itens_manuais') or [])

    unidades = {}
    for item in estado['inadimplencia']:
        if item['decisao'] == 'abater':
            unidades.setdefault(item['unidade'], []).append(_valor_revisado(item))
    impacto = sum(sum(v) / len(v) for v in unidades.values())
    return R2, impacto


def _incluir_itens_manuais(R, itens):
    """R vem do cache original recalculado; nunca acumula adições de previews."""
    receitas = 0.0
    receita_base = (R.get('cenarios') or {}).get('com_fundo', {}).get('receita_anual', R.get('receita_anual') or 0)
    fundo = (R.get('cenarios') or {}).get('fundo_reserva_anual', R.get('fundo_reserva_anual') or 0)
    ordinarias = list((R.get('cenarios') or {}).get('receitas_ordinarias') or [])
    if itens and not ordinarias:
        ordinarias = [{'classe': 'Taxas de Condomínio', 'mensal': round(
            (receita_base - fundo) / 12, 2)}]
    for item in itens:
        mensal = float(item['valor'])
        anual = round(mensal * 12, 2)
        if item['tipo'] == 'receita':
            receitas += anual
            ordinarias.append({'classe': item['nome'], 'mensal': mensal})
        else:
            R['linhas'].append({'grupo': 'Despesas adicionadas', 'classe': item['nome'],
                'base': 0.0, 'deducao': -anual, 'final': anual, 'manual': True,
                'regra': 'Adicionada manualmente: valor mensal × 12', 'n_meses': 12})
            R['subtotal'] += anual
    R['total_previsto'] = R['subtotal'] * (1 + R['inflacao_pct'])
    R['receita_anual'] = receita_base + receitas
    R['cenarios'] = core.calcular_cenarios(R['receita_anual'], fundo,
        R['total_previsto'], (R.get('cenarios') or {}).get('receitas_nao_ordinarias') or [], ordinarias)


def _impacto_partes(estado):
    """Impacto mensal da inadimplência por receita ({'taxa', 'fundo', 'agua', 'gas'}).

    Mesma conta de `impacto` (média por unidade dos valores revisados); item
    sem partes (PDF, Condo21, Group) vai todo para a taxa. Valor editado na
    revisão escala as partes na mesma proporção."""
    unidades = {}
    for item in estado.get('inadimplencia') or []:
        if item.get('decisao') != 'abater':
            continue
        revisado = _valor_revisado(item)
        partes = item.get('partes') or {'taxa': float(item.get('valor') or 0)}
        original = sum(partes.values())
        fator = revisado / original if abs(original) > 0.005 else 0.0
        if abs(original) <= 0.005:
            partes, fator = {'taxa': revisado}, 1.0
        unidades.setdefault(item['unidade'], []).append({k: v * fator for k, v in partes.items()})
    total = {}
    for lista in unidades.values():
        for partes in lista:
            for k, v in partes.items():
                total[k] = total.get(k, 0.0) + v / len(lista)
    return {k: round(v, 2) for k, v in total.items() if abs(v) > 0.005}


def _atualizar_resumo_calculado(estado, R, impacto):
    for campo in ('subtotal', 'total_previsto', 'desconsideracoes', 'receita_anual'):
        estado['resumo'][campo] = round(R.get(campo) or 0, 2)
    for campo in ('prov_laudo', 'prov_incendio'):  # resto de sessões antigas
        estado['resumo'].pop(campo, None)
    estado['resumo'].update(receita_mensal=round((R.get('receita_anual') or 0) / 12, 2),
        impacto_receita_mensal=round(impacto, 2), impacto_receita_partes=_impacto_partes(estado),
        cenarios=R.get('cenarios'), inflacao=R.get('inflacao_pct', core.INFLACAO))
    estado['linhas_contas'] = [{**l, 'monthly': []} for l in R['linhas']]
    estado['previsao_final'] = []


def _montar_lancamentos_contas(des):
    """Cria a trilha auditavel, preservando o indice original de cada lancamento."""
    return [{
        'id': idx,
        'grupo': it.get('grupo') or 'Sem grupo',
        'classe': it.get('classe') or 'Sem classe',
        'data': str(it.get('data') or ''),
        'descricao': it.get('descricao') or '',
        'valor_pago': round(float(it.get('valor_pago') or 0), 2),
        'categoria_inicial': it.get('cat') or 'Recorrente',
        'motivo': it.get('motivo') or '',
        'decisao': ('deduzir' if it.get('cat') == 'Extraordinaria'
                    else 'pendente' if it.get('cat') == 'Revisar'
                    else 'manter'),
    } for idx, it in enumerate((des or {}).get('itens') or [])]


def _itens_inadimplencia_tela(inad):
    """Itens de inadimplência da revisão: um por unidade crítica (última parcela em atraso)."""
    inad_itens = []
    if not inad:
        return inad_itens
    # Apenas inadimplência crítica: 3+ meses consecutivos sem pagar.
    # Para cada unidade, a previsão abate somente a taxa condominial da
    # última parcela em atraso, jamais a soma de parcelas vencidas.
    ultima_critica = {}
    for original_id, it in enumerate(inad.get('itens') or []):
        critica = it.get('critica', (it.get('meses_atraso') or 0) >= 3)
        classe = core._norm(it.get('classe'))
        # Alma e Group marcam o que se abate (boleto inteiro). Condo21: classe de taxa,
        # nunca o Compl.Tx.Condomínio do mesmo mês (Le Corsaire 27/11/2026: abatia 159,63
        # do complemento em vez da taxa de 1.553,95).
        eh_taxa_condominio = it.get('taxa_condominio', core._eh_taxa_condominio_condo21(classe))
        if not critica or not eh_taxa_condominio:
            continue
        unidade = it.get('unidade') or ''
        atual = ultima_critica.get(unidade)
        # mes_ref é MM/AAAA: comparar como texto pegava 12/2025 em vez de 09/2026.
        if atual is None or _chave_mes(it.get('mes_ref')) > _chave_mes(atual[1].get('mes_ref')):
            ultima_critica[unidade] = (original_id, it)

    # Condo21 (inad01 vem por classe, uma linha por receita): o fundo de
    # reserva do mesmo mês da unidade sai junto com a taxa (José Henrique,
    # 05/11/2026, Prainha). Alma/Group já trazem o boleto inteiro.
    fundo_condo21 = defaultdict(float)
    for it in inad.get('itens') or []:
        classe = core._norm(it.get('classe'))
        if 'taxa_condominio' not in it and 'fundo' in classe and 'reserva' in classe:
            fundo_condo21[(it.get('unidade') or '', it.get('mes_ref'))] += float(it.get('valor') or 0)

    for original_id, it in ultima_critica.values():
        partes = it.get('partes')
        if not partes and 'taxa_condominio' not in it:
            fundo = round(fundo_condo21.get((it.get('unidade') or '', it.get('mes_ref')), 0.0), 2)
            if fundo > 0.005:
                partes = {'taxa': round(it['valor'], 2), 'fundo': fundo}
        inad_itens.append({
            'id': original_id,
            'unidade': it['unidade'],
            'classe': it['classe'],
            'mes_ref': it['mes_ref'],
            'vencimento': str(it['vencimento'] or ''),
            'valor': round(sum(partes.values()) if partes else it['valor'], 2),
            'meses_atraso': it['meses_atraso'],
            'critica': True,
            'decisao': 'abater',
            'ultima_parcela': it.get('mes_ref', ''),
            'regra_inad': it.get('regra_inad'),
            # FIN00801: valor por receita (taxa, fundo, água, gás), cada
            # parte sai da sua linha no relatório (José Henrique, 04/11/2026).
            **({'partes': partes, 'fora_do_abatimento': it.get('fora_do_abatimento') or {}}
               if partes else {}),
        })
    return inad_itens


def _montar_estado(sid, nome, ano, R, tem_fundo_reserva=None):
    """Converte o resultado de core.analisar() no payload de revisao humana."""
    des = R.get('des') or {}
    itens_des = des.get('itens') or []

    extraordinarias, revisar = [], []
    for idx, it in enumerate(itens_des):
        item = {
            'id': idx,
            'grupo': it['grupo'],
            'classe': it['classe'],
            'data': str(it['data'] or ''),
            'descricao': it['descricao'],
            'valor': round(it['valor_pago'], 2),
            'motivo': it['motivo'],
            'n_meses': it.get('n_meses'),
        }
        if it['cat'] == 'Extraordinaria':
            # 'Aprendizado' só aparece em caches antigos (recurso retirado em 23/10/2026).
            item['origem'] = ('Aprendizado' if (it['motivo'] or '').startswith('Aprendizado humano:')
                              else 'IA' if (it['motivo'] or '').startswith('IA:') else 'Regra')
            item['decisao'] = 'aprovada'        # default: remover da base
            extraordinarias.append(item)
        elif it['cat'] == 'Revisar':
            item['origem'] = 'IA' if (it['motivo'] or '').startswith('IA:') else 'Regra'
            item['decisao'] = 'pendente'        # humano decide
            revisar.append(item)

    inad = R.get('inad') or None
    inad_itens = _itens_inadimplencia_tela(inad)

    linhas = [{
        'grupo': l['grupo'], 'classe': l['classe'],
        'base': round(l['base'], 2), 'deducao': round(l['deducao'], 2),
        'final': round(l['final'], 2), 'regra': l['regra'],
        'n_meses': l['n_meses'],
    } for l in (R.get('linhas') or [])]
    lancamentos_contas = _montar_lancamentos_contas(des)

    bal = R.get('bal') or {}
    return {
        'sessao_id': sid,
        'nome_condominio': nome,
        'ano_previsao': ano,
        'tem_fundo_reserva': tem_fundo_reserva,
        'criado_em': datetime.datetime.now().isoformat(timespec='seconds'),
        'modelo_ia': core._ia_modelo(),
        'ia_ativa': core._ia_disponivel(),
        'origem_sistema': R.get('origem_sistema', 'condo21'),
        'sistemas': R.get('sistemas', ['condo21', 'alma'] if R.get('origem_sistema') == 'misto' else [R.get('origem_sistema', 'condo21')]),
        'inadimplencia_apurada': R.get('inadimplencia_apurada', R.get('origem_sistema') != 'group'),
        'avisos_importacao': R.get('divergencias', []),
        'alertas_revisao': R.get('alertas_r6', []),
        'cobertura': R.get('cobertura', {}),
        'resumo': {
            'base_total': round(R['base_total'], 2),
            'desconsideracoes': round(R['desconsideracoes'], 2),
            'subtotal': round(R['subtotal'], 2),
            'inflacao': core.INFLACAO,
            'total_previsto': round(R['total_previsto'], 2),
            'receita_anual': round(R.get('receita_anual') or 0, 2),
            'receita_mensal': round((R.get('receita_anual') or 0) / 12, 2),
            'rec_mes_ref': (R.get('rec') or {}).get('mes_ref'),
            'n_meses_balanco': bal.get('n_meses'),
            'ultimo_reajuste': None,  # 'AAAA-MM', preenchido na revisao p/ o relatorio PDF
            'cenarios': R.get('cenarios'),
            'periodo': [str((des.get('periodo') or ('', ''))[0]),
                        str((des.get('periodo') or ('', ''))[1])],
        },
        'itens_manuais': [],
        'extraordinarias': extraordinarias,
        'revisar': revisar,
        'inadimplencia': inad_itens,
        'inad_meta': ({
            'total': round(inad.get('total') or 0, 2),
            'critica': round(inad.get('critica') or 0, 2),
            'data_base': str(inad.get('data_base') or ''),
            'meses_considerados': inad.get('meses_considerados'),
        } if inad else None),
        'linhas_contas': linhas,
        'lancamentos_contas': lancamentos_contas,
        'previsao_final': [],
        'status': 'em_revisao',
    }


# ---------------------------------------------------------------------------
# Modelo de decisoes
# ---------------------------------------------------------------------------
class ItemManual(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    tipo: Literal['receita', 'despesa']
    nome: str = Field(min_length=1, max_length=120, pattern=r'\S')
    valor: float = Field(gt=0, le=1000000000, allow_inf_nan=False, multiple_of=0.01)

    @field_validator('nome', mode='before')
    @classmethod
    def limpar_nome(cls, value):
        return value.strip() if isinstance(value, str) else value


class Decisoes(BaseModel):
    itens_manuais: list[ItemManual] | None = Field(default=None, max_length=200)
    extraordinarias: dict = Field(default_factory=dict)
    revisar: dict = Field(default_factory=dict)
    inadimplencia: dict = Field(default_factory=dict)
    lancamentos: dict = Field(default_factory=dict)
    # Ignorado: o aumento previsto é fixo em core.INFLACAO (10%).
    inflacao_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    # 'AAAA-MM' (ex.: '2022-03') — mes/ano do ultimo reajuste da taxa
    # condominial, usado no item 6 do relatorio PDF. None = nao informado.
    ultimo_reajuste: str | None = Field(default=None, max_length=7)
    com_fundo: bool = Field(default=True)  # True = incluir Fundo de Reserva nas receitas
    # Item 7 sem reajuste nos dois cenários: "pelo menos X%" se o fundo for preservado
    # (José 27/11/2026). None = mantém o salvo (padrão 5%); 0 = não sugerir.
    reajuste_fundo_preservado: float | None = Field(default=None, ge=0.0, le=100.0)

    @field_validator('itens_manuais')
    @classmethod
    def ids_unicos(cls, itens):
        if itens and len({i.id for i in itens}) != len(itens):
            raise ValueError('Lançamentos manuais com identificadores repetidos.')
        return itens


# ---------------------------------------------------------------------------
# Startup — sessões NUNCA são removidas automaticamente
# ---------------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    # O "aprendizado" (memória das decisões da revisão aplicada às análises
    # seguintes) foi retirado em 23/10/2026 a pedido da usuária: generalizava
    # decisões de um condomínio para outros (tarifas, água e gás do Forte Way).
    # A tabela aprendizado_despesas fica no banco, sem uso.
    logger.info('Backend iniciado — sessões preservadas permanentemente')


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.get("/api/health")
async def health():
    db_ok = db.verificar_conexao()
    return {"status": "ok" if db_ok else "degraded", "db": "connected" if db_ok else "disconnected"}


# ---------------------------------------------------------------------------
# 1) UPLOAD + ANALISE
# ---------------------------------------------------------------------------
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB por arquivo

@app.post('/api/sessao')
async def criar_sessao(
    nome_condominio: str = Form(..., max_length=200),
    ano_previsao: int = Form(..., ge=2000, le=2100),
    # Compatibilidade com o fluxo Condo21 já em produção: solicitações das
    # versões anteriores da tela não enviam esse campo e sempre trabalharam
    # com fundo de reserva incluído.
    tem_fundo_reserva: bool = Form(True),
    balanual: UploadFile = File(None),
    desbai: UploadFile = File(None),
    rec: UploadFile = File(None),
    dessin: UploadFile = File(None),
    inad: UploadFile = File(None),
    origem_sistema: str = Form('condo21'),
    periodo_inicio: str | None = Form(None),
    periodo_fim: str | None = Form(None),
    alma_inicio: str | None = Form(None),
    alma_bal: UploadFile = File(None),
    alma_fin: UploadFile = File(None),
    alma_rec: UploadFile = File(None),
    alma_inad: UploadFile = File(None),
    sem_inadimplencia_alma: bool = Form(False),
    sistemas: str | None = Form(None),
    group_bal: UploadFile = File(None),
    group_des: UploadFile = File(None),
    group_rec: UploadFile = File(None),
    group_inad: UploadFile = File(None),
):
    """Grava a sessão e os arquivos no momento do clique; só então valida.

    Upload recusado continua no banco (etapa ``erro_validacao`` + mensagem) para
    investigação, e a tela mostra o protocolo (id da sessão). Antes de 10/2026 a
    validação vinha primeiro e o arquivo recusado se perdia (Forte Way, Aldeia das Asas).
    """
    sid = uuid.uuid4().hex[:12]
    arquivos = {}
    for campo, up in (('balanual', balanual), ('desbai', desbai), ('rec', rec), ('dessin', dessin),
                      ('inad', inad), ('alma_bal', alma_bal), ('alma_fin', alma_fin), ('alma_rec', alma_rec),
                      ('alma_inad', alma_inad), ('group_bal', group_bal), ('group_des', group_des),
                      ('group_rec', group_rec), ('group_inad', group_inad)):
        if up is None:
            continue
        conteudo = await up.read(MAX_UPLOAD_BYTES + 1)
        await up.seek(0)
        if conteudo and len(conteudo) <= MAX_UPLOAD_BYTES:
            arquivos[campo] = conteudo
    formulario = {'origem_sistema': origem_sistema, 'sistemas': sistemas, 'periodo_inicio': periodo_inicio,
                  'periodo_fim': periodo_fim, 'alma_inicio': alma_inicio,
                  'sem_inadimplencia_alma': sem_inadimplencia_alma, 'recebido': True}
    db.registrar_recebimento(sid, nome_condominio.strip() or '(sem nome)', ano_previsao, tem_fundo_reserva,
                             arquivos, json.dumps(formulario))
    logger.info('Upload %s recebido: %s (%s) %s', sid, nome_condominio.strip(), ano_previsao, sorted(arquivos))
    try:
        return await _validar_e_registrar(sid, set(arquivos), nome_condominio=nome_condominio, ano_previsao=ano_previsao, tem_fundo_reserva=tem_fundo_reserva, balanual=balanual, desbai=desbai, rec=rec, dessin=dessin, inad=inad, origem_sistema=origem_sistema, periodo_inicio=periodo_inicio, periodo_fim=periodo_fim, alma_inicio=alma_inicio, alma_bal=alma_bal, alma_fin=alma_fin, alma_rec=alma_rec, alma_inad=alma_inad, sem_inadimplencia_alma=sem_inadimplencia_alma, sistemas=sistemas, group_bal=group_bal, group_des=group_des, group_rec=group_rec, group_inad=group_inad)
    except HTTPException as exc:
        logger.warning('Upload %s recusado: %s', sid, exc.detail)
        db.marcar_etapa(sid, 'erro_validacao', str(exc.detail))
        raise HTTPException(exc.status_code, f'{exc.detail} (Protocolo {sid})') from exc
    except Exception as exc:
        logger.exception('Upload %s falhou na validação', sid)
        db.marcar_etapa(sid, 'erro_validacao', repr(exc)[:5000])
        raise


async def _validar_e_registrar(
    sid: str, recebidos: set,
    nome_condominio: str = Form(..., max_length=200),
    ano_previsao: int = Form(..., ge=2000, le=2100),
    # Compatibilidade com o fluxo Condo21 já em produção: solicitações das
    # versões anteriores da tela não enviam esse campo e sempre trabalharam
    # com fundo de reserva incluído.
    tem_fundo_reserva: bool = Form(True),
    balanual: UploadFile = File(None),
    desbai: UploadFile = File(None),
    rec: UploadFile = File(None),
    dessin: UploadFile = File(None),
    inad: UploadFile = File(None),
    origem_sistema: str = Form('condo21'),
    periodo_inicio: str | None = Form(None),
    periodo_fim: str | None = Form(None),
    alma_inicio: str | None = Form(None),
    alma_bal: UploadFile = File(None),
    alma_fin: UploadFile = File(None),
    alma_rec: UploadFile = File(None),
    alma_inad: UploadFile = File(None),
    sem_inadimplencia_alma: bool = Form(False),
    sistemas: str | None = Form(None),
    group_bal: UploadFile = File(None),
    group_des: UploadFile = File(None),
    group_rec: UploadFile = File(None),
    group_inad: UploadFile = File(None),
):
    nome_condominio = nome_condominio.strip()
    if not nome_condominio:
        raise HTTPException(400, 'Nome do condomínio é obrigatório.')

    selecionados = None
    if sistemas is not None:
        try:
            selecionados = json.loads(sistemas)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, 'Seleção de sistemas inválida.') from exc
        if (not isinstance(selecionados, list) or not selecionados
                or any(not isinstance(s, str) or s not in ('condo21', 'alma', 'group') for s in selecionados)
                or len(set(selecionados)) != len(selecionados)):
            raise HTTPException(400, 'Selecione um ou mais sistemas: Condo21, Alma e Group.')
        selecionados = [s for s in ('condo21', 'group', 'alma') if s in selecionados]
        origem_sistema = selecionados[0] if len(selecionados) == 1 else 'misto'
        necessarios = {}
        # Com o Alma no conjunto, receita e inadimplência atuais vêm só dele; os
        # demais sistemas entram apenas com as despesas detalhadas (José, 10/2026).
        com_alma = 'alma' in selecionados
        if 'condo21' in selecionados:
            necessarios.update(desbai=desbai) if com_alma else necessarios.update(balanual=balanual, desbai=desbai, rec=rec)
        if 'alma' in selecionados:
            necessarios.update(alma_bal=alma_bal, alma_fin=alma_fin, alma_rec=alma_rec)
            if not alma_inad and not sem_inadimplencia_alma:
                raise HTTPException(400, 'Envie a inadimplência do Alma ou marque que não há inadimplência nessa fonte.')
            if alma_inad and sem_inadimplencia_alma:
                raise HTTPException(400, 'Escolha enviar inadimplência Alma ou declarar ausência de inadimplência.')
        if 'group' in selecionados:
            necessarios.update(group_des=group_des) if com_alma else necessarios.update(group_bal=group_bal, group_des=group_des, group_rec=group_rec)
        faltantes = [campo for campo, upload in necessarios.items() if upload is None]
        if faltantes:
            raise HTTPException(400, 'Envie os relatórios obrigatórios dos sistemas selecionados: ' + ', '.join(faltantes))
        if bool(periodo_inicio) != bool(periodo_fim):
            raise HTTPException(400, 'Informe início e fim do período, ou deixe ambos em branco.')
        if periodo_inicio:
            try:
                from parsers_alma import months_between
                months_between(periodo_inicio, periodo_fim)
            except ValueError as exc:
                raise HTTPException(400, f'Período inválido: {exc}') from exc
    elif origem_sistema not in ('condo21', 'misto', 'group'):
        raise HTTPException(400, 'Selecione Condo21, Condo21 + Alma ou Group.')
    if not selecionados and origem_sistema == 'group' and any((dessin, inad, alma_bal, alma_fin, alma_rec, alma_inad,
                                         periodo_inicio, periodo_fim, sem_inadimplencia_alma)):
        raise HTTPException(400, 'Group: envie somente o balancete anual, despesas detalhadas e receitas por unidade em XLS ou XLSX.')
    if not selecionados and origem_sistema == 'misto':
        if not all((alma_bal, alma_fin, alma_rec)):
            raise HTTPException(400, 'No uso conjunto, envie o demonstrativo por período, FIN e contas a receber (ou rateio por unidade) do Alma.')
        if not alma_inad and not sem_inadimplencia_alma:
            raise HTTPException(400, 'Envie a inadimplência do Alma ou marque que não há inadimplência nessa fonte.')
        if alma_inad and sem_inadimplencia_alma:
            raise HTTPException(400, 'Escolha enviar o relatório de inadimplência Alma ou declarar ausência de inadimplência.')
        if bool(periodo_inicio) != bool(periodo_fim):
            raise HTTPException(400, 'Informe início e fim do período, ou deixe ambos em branco.')
        if periodo_inicio:
            try:
                from parsers_alma import months_between
                months_between(periodo_inicio, periodo_fim)
            except ValueError as exc:
                raise HTTPException(400, f'Período inválido: {exc}')

    if alma_inicio:
        if not selecionados or not {'group', 'alma'} <= set(selecionados):
            raise HTTPException(400, 'O mês de mudança para Alma exige Group e Alma selecionados.')
        try:
            from parsers_alma import months_between
            months_between(alma_inicio, alma_inicio)
        except ValueError as exc:
            raise HTTPException(400, 'Mês de mudança para Alma inválido.') from exc

    uploads = {
        'balanual': balanual,
        'desbai': desbai,
        'rec': rec,
        'dessin': dessin,
        'inad': inad,
    }
    if selecionados:
        uploads = dict(necessarios)
        if 'condo21' in selecionados and 'alma' not in selecionados:
            uploads.update(dessin=dessin, inad=inad if len(selecionados) == 1 else None)
        if selecionados == ['group']:
            # Opcional, como o inad01 do Condo21; com o Alma a inadimplência vem dele.
            uploads['group_inad'] = group_inad
        if 'alma' in selecionados:
            uploads['alma_inad'] = alma_inad
    elif origem_sistema == 'misto':
        uploads = {'desbai': desbai, 'alma_bal': alma_bal, 'alma_fin': alma_fin,
                   'alma_rec': alma_rec, 'alma_inad': alma_inad}
    file_bytes = {}
    for chave, up in uploads.items():
        if up is None:
            continue
        extension = '.xlsx' if origem_sistema == 'group' and not selecionados else os.path.splitext(ARQUIVOS_ESPERADOS[chave])[1]
        group_file = chave.startswith('group_') or (origem_sistema == 'group' and not selecionados)
        extensions = ('.xls', '.xlsx') if group_file else (extension,)
        if chave in ('alma_rec', 'alma_inad'):
            # Um OU outro: Contas a receber (PDF) ou Rateio por Unidade (XLSX);
            # inadimplência em PDF ou FIN00801 (XLSX). O conteúdo decide.
            extensions = ('.pdf', '.xlsx')
        if not up.filename or not up.filename.lower().endswith(extensions):
            if extension == '.xls' and up.filename and up.filename.lower().endswith('.xlsx'):
                raise HTTPException(400, f'Arquivo {up.filename}: este campo é do Condo21 e aceita XLS. Se os relatórios são da Group, selecione Group e envie os três arquivos nas caixas da Group.')
            raise HTTPException(400, f'Arquivo {up.filename}: use o formato {" ou ".join(extensions)} para esse relatório.')
        # Validar tamanho
        if up.size and up.size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f'Arquivo {up.filename} excede o limite de 20 MB.')
        conteudo = await up.read(MAX_UPLOAD_BYTES + 1)
        if len(conteudo) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f'Arquivo {up.filename} excede o limite de 20 MB.')
        if not conteudo:
            raise HTTPException(400, f'Arquivo {up.filename} está vazio.')
        if extension == '.xls' and conteudo.startswith(b'PK\x03\x04'):
            raise HTTPException(400, f'Arquivo {up.filename}: o conteúdo está em XLSX, embora o nome termine em XLS. Para relatórios da Group, selecione Group e use os arquivos XLSX originais.')
        file_bytes[chave] = conteudo

    if not selecionados and origem_sistema == 'misto' and 'desbai' not in file_bytes:
        raise HTTPException(400, 'Arquivo obrigatório ausente: desbai06 do Condo21')
    if not selecionados and origem_sistema != 'misto' and ('balanual' not in file_bytes or 'desbai' not in file_bytes or 'rec' not in file_bytes):
        raise HTTPException(400, 'Arquivos obrigatorios ausentes (balanual, desbai06 e REC)')
    if origem_sistema == 'group' and not selecionados:
        # Validar estrutura e condomínio antes de persistir a sessão ou chamar IA.
        from parsers_group import FILES, load_group
        def validar_group():
            with tempfile.TemporaryDirectory() as folder:
                for campo, filename in FILES.items():
                    with open(os.path.join(folder, filename), 'wb') as output:
                        output.write(file_bytes[campo])
                return load_group(folder, core)
        try:
            await asyncio.to_thread(validar_group)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if selecionados:
        from parsers_sistemas import load_selected
        def validar_selecao():
            with tempfile.TemporaryDirectory() as folder:
                for campo, conteudo in file_bytes.items():
                    with open(os.path.join(folder, ARQUIVOS_ESPERADOS[campo]), 'wb') as output:
                        output.write(conteudo)
                with open(os.path.join(folder, 'importacao.json'), 'w', encoding='utf-8') as output:
                    json.dump({'sistemas': selecionados, 'periodo_inicio': periodo_inicio,
                               'periodo_fim': periodo_fim, 'alma_inicio': alma_inicio, 'sem_inadimplencia_alma': sem_inadimplencia_alma}, output)
                load_selected(folder, core)
        try:
            await asyncio.to_thread(validar_selecao)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            logger.warning('Relatório inválido na seleção %s: %s', selecionados, exc)
            raise HTTPException(400, 'Não foi possível ler os relatórios dos sistemas selecionados. Confira os formatos e envie as exportações originais.') from exc
    # Os arquivos já estão gravados desde o recebimento; ficam só os que a
    # análise usa, para a restauração não ler um relatório fora da seleção.
    for campo in recebidos - set(file_bytes):
        db.salvar_arquivo(sid, campo, None)
    config = {
        'origem_sistema': origem_sistema, 'periodo_inicio': periodo_inicio,
        'periodo_fim': periodo_fim, 'alma_inicio': alma_inicio, 'sem_inadimplencia_alma': sem_inadimplencia_alma,
    }
    if selecionados:
        config['sistemas'] = selecionados
    db.salvar_config_importacao(sid, json.dumps(config))
    db.marcar_etapa(sid, 'validado')
    logger.info(f'Sessao {sid} criada: {nome_condominio.strip()} ({ano_previsao})')

    return {'sessao_id': sid, 'nome_condominio': nome_condominio.strip(),
            'ano_previsao': ano_previsao, 'status': 'pendente'}


@app.get('/api/sessao/{sid}/analisar')
async def analisar_sse(sid: str):
    """SSE endpoint: executa analise e transmite progresso em tempo real."""
    from fastapi.responses import StreamingResponse

    row = db.carregar_sessao(sid)
    if not row:
        raise HTTPException(404, 'Sessao nao encontrada')
    if row.get('etapa') in ('recebido', 'erro_validacao'):
        raise HTTPException(409, f'Os relatórios desta sessão não passaram na validação (Protocolo {sid}). Envie novamente.')

    eventos = []
    lock = threading.Lock()
    cancelado = threading.Event()  # sinaliza cancelamento para a thread de analise

    def on_progress(p):
        if cancelado.is_set():
            return
        with lock:
            eventos.append(p)

    async def gerar():
        loop = asyncio.get_event_loop()
        future = None

        try:
            # Reconstitui arquivos do MySQL para diretorio temporario
            with tempfile.TemporaryDirectory() as tmpdir:
                _restaurar_arquivos(row, tmpdir)

                # Inicia analise em thread
                future = loop.run_in_executor(None, core.analisar, tmpdir, on_progress)

                # Stream progress enquanto analise roda
                last_idx = 0
                while not future.done():
                    await asyncio.sleep(0.3)
                    with lock:
                        while last_idx < len(eventos):
                            ev = eventos[last_idx]
                            last_idx += 1
                            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    yield ": keepalive\n\n"  # mantem conexao viva durante fases longas (IA, parsing)

                # Pega ultimos eventos
                with lock:
                    while last_idx < len(eventos):
                        ev = eventos[last_idx]
                        last_idx += 1
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

                # Resultado final
                R = future.result()
                db.salvar_cache_analise(sid, _json_dumps(R))

                nome = row['nome_condominio']
                ano = row['ano_previsao']
                tem_fr = row.get('tem_fundo_reserva')
                tem_fr = None if tem_fr is None else bool(tem_fr)
                estado = _montar_estado(sid, nome, ano, R, tem_fr)
                _salvar_estado_sync(sid, estado)
                db.marcar_etapa(sid, 'analisado')

                yield f"data: {json.dumps({'done': True, 'sessao_id': sid}, ensure_ascii=False)}\n\n"

        except asyncio.CancelledError:
            cancelado.set()
            logger.warning('SSE cancelado pelo cliente — sessao %s', sid)
            # Tenta cancelar a future se ainda nao terminou
            if future is not None and not future.done():
                future.cancel()
        except Exception as exc:
            logger.exception('Erro na analise SSE da sessao %s', sid)
            try:
                db.marcar_etapa(sid, 'erro_analise', repr(exc)[:5000])
            except Exception:
                logger.exception('Não foi possível registrar o erro da sessão %s', sid)
            # A excecao tecnica fica no log; o navegador recebe uma mensagem
            # acionavel e nao transforma ``None.get`` em erro da interface.
            mensagem = str(exc) if isinstance(exc, ValueError) else 'Não foi possível concluir a análise. Confira os arquivos enviados e tente novamente.'
            yield f"data: {json.dumps({'error': mensagem}, ensure_ascii=False)}\n\n"

    return StreamingResponse(gerar(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.post('/api/sessao/{sid}/reanalisar')
async def reanalisar_sincrono(sid: str):
    """Re-executa a analise completa (IA + regras) nos arquivos ja enviados.
    Equivale a fazer upload novamente — gera um calculo novo do zero."""
    row = db.carregar_sessao(sid)
    if not row:
        raise HTTPException(404, 'Sessao nao encontrada')
    if row.get('etapa') in ('recebido', 'erro_validacao'):
        raise HTTPException(409, f'Os relatórios desta sessão não passaram na validação (Protocolo {sid}). Envie novamente.')

    loop = asyncio.get_event_loop()
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            _restaurar_arquivos(row, tmpdir)

            # Executa analise completa em thread separada
            R = await loop.run_in_executor(None, core.analisar, tmpdir)
            db.salvar_cache_analise(sid, _json_dumps(R))

            nome = row['nome_condominio']
            ano = row['ano_previsao']

            estado = _montar_estado(sid, nome, ano, R, row.get('tem_fundo_reserva'))
            anterior = json.loads(row.get('estado_json') or '{}')
            estado['itens_manuais'] = anterior.get('itens_manuais') or []
            R2, impacto = _recalcular_com_decisoes(sid, estado)
            _atualizar_resumo_calculado(estado, R2, impacto)
            _salvar_estado_sync(sid, estado)
            db.marcar_etapa(sid, 'analisado')

            return estado
    except Exception as exc:
        logger.exception('Erro na reanalise da sessao %s: %s', sid, exc)
        try:
            db.marcar_etapa(sid, 'erro_analise', repr(exc)[:5000])
        except Exception:
            logger.exception('Não foi possível registrar o erro da sessão %s', sid)
        raise HTTPException(500, f'Erro ao reanalisar: {exc}')


def _salvar_estado_sync(sid, estado):
    db.salvar_estado(sid, json.dumps(estado, ensure_ascii=False, default=str))


# ---------------------------------------------------------------------------
# 2) CONSULTA
# ---------------------------------------------------------------------------
@app.get('/api/sessao/{sid}')
def obter_sessao(sid: str):
    estado = _carregar_estado(sid)
    lancamentos = estado.get('lancamentos_contas') or []
    precisa_migrar = 'lancamentos_contas' not in estado or any(
        'decisao' not in item for item in lancamentos
    )
    if precisa_migrar:
        R = _obter_R(sid)
        estado['lancamentos_contas'] = _montar_lancamentos_contas(R.get('des'))
        decisoes_existentes = {
            item['id']: ('deduzir' if item.get('decisao') == 'aprovada' else
                         'pendente' if item.get('decisao') == 'pendente' else 'manter')
            for item in (estado.get('extraordinarias') or []) + (estado.get('revisar') or [])
        }
        for item in estado['lancamentos_contas']:
            if item['id'] in decisoes_existentes:
                item['decisao'] = decisoes_existentes[item['id']]
        db.salvar_estado(sid, json.dumps(estado, ensure_ascii=False, default=str))
        logger.info(
            'Sessao %s migrada: %d lancamentos adicionados a auditoria de contas',
            sid, len(estado['lancamentos_contas']),
        )
    return estado


@app.delete("/api/sessao/{sid}")
def deletar_sessao(sid: str):
    """Remove uma sessao e todos os seus dados."""
    try:
        db.deletar_sessao(sid)
        return {"ok": True}
    except Exception as e:
        raise HTTPException(500, f"Erro ao deletar sessao: {e}")


@app.get('/api/sessoes')
def listar_sessoes():
    sessoes = db.listar_sessoes()
    return [{
        'sessao_id': s['id'],
        'nome': s['nome_condominio'],
        'ano': s['ano_previsao'],
        'criado_em': str(s['criado_em']),
        'status': s.get('status', 'em_revisao'),
        'etapa': s.get('etapa'),
    } for s in sessoes]


# ---------------------------------------------------------------------------
# 3) DECISOES + GERACAO DIRETA DO PDF
# ---------------------------------------------------------------------------
@app.post('/api/sessao/{sid}/preview')
def preview(sid: str, dec: Decisoes):
    """Recalcula subtotal/total/impacto com as decisoes atuais SEM gerar o xlsx.
    Permite que a interface atualize os numeros ao vivo a cada clique."""
    estado = _carregar_estado(sid)
    _aplicar_decisoes(estado, dec)
    R2, impacto = _recalcular_com_decisoes(sid, estado)
    return {'ok': True,
            'subtotal': round(R2['subtotal'], 2),
            'total_previsto': round(R2['total_previsto'], 2),
            'impacto_receita_mensal': round(impacto, 2),
            'inflacao': R2.get('inflacao_pct'),
            'cenarios': R2.get('cenarios')}


def _preparar_estado_relatorio(sid: str, dec: Decisoes):
    """Aplica as decisões, recalcula e persiste; base comum do PDF e do DOCX."""
    inicio = time.perf_counter()
    estado = _carregar_estado(sid)

    _aplicar_decisoes(estado, dec)
    pendentes = [
        item for item in (estado['extraordinarias'] + estado['revisar'])
        if item.get('decisao') == 'pendente'
    ]
    if pendentes:
        raise HTTPException(
            400,
            f'Existem {len(pendentes)} itens pendentes de revisão. '
            'Decida se cada item deve ser removido ou mantido antes de gerar o relatório.'
        )
    _preparar_explicacoes(estado)
    R2, impacto_receita = _recalcular_com_decisoes(sid, estado)
    recalculado = time.perf_counter()
    _atualizar_resumo_calculado(estado, R2, impacto_receita)
    estado['com_fundo'] = dec.com_fundo
    db.salvar_estado(sid, json.dumps(estado, ensure_ascii=False, default=str))
    return estado, inicio, recalculado


def _logo_relatorio():
    logo_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'assets', 'logo.png')
    return logo_path if os.path.exists(logo_path) else None


@app.post('/api/sessao/{sid}/relatorio-pdf')
def relatorio_pdf(sid: str, dec: Decisoes):
    """Aplica as decisões e devolve o PDF, sem criar documento XLSX intermediário."""
    estado, inicio, recalculado = _preparar_estado_relatorio(sid, dec)
    inicio_render = time.perf_counter()
    pdf_bytes = gerar_relatorio_pdf(estado, logo_path=_logo_relatorio())
    fim = time.perf_counter()
    logger.info('PDF sessão %s: preparação/cálculo %.2fs; persistência %.2fs; renderização %.2fs; total %.2fs',
                sid, recalculado - inicio, inicio_render - recalculado, fim - inicio_render, fim - inicio)
    filename = f"Relatorio {estado['ano_previsao']} - {estado['nome_condominio']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type='application/pdf',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'Cache-Control': 'no-store, max-age=0',
        },
    )


@app.post('/api/sessao/{sid}/relatorio-docx')
def relatorio_docx(sid: str, dec: Decisoes):
    """Mesmo relatório do PDF, em Word editável."""
    estado, _, _ = _preparar_estado_relatorio(sid, dec)
    docx_bytes = gerar_relatorio_docx(estado, logo_path=_logo_relatorio())
    filename = f"Relatorio {estado['ano_previsao']} - {estado['nome_condominio']}.docx"
    return Response(
        content=docx_bytes,
        media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'Cache-Control': 'no-store, max-age=0',
        },
    )


@app.post('/api/sessao/{sid}/relatorio-xlsx')
def relatorio_xlsx(sid: str, dec: Decisoes):
    """Mesmo relatório do PDF, com as somas em fórmulas do Excel."""
    estado, _, _ = _preparar_estado_relatorio(sid, dec)
    xlsx_bytes = gerar_relatorio_xlsx(estado, logo_path=_logo_relatorio())
    filename = f"Relatorio {estado['ano_previsao']} - {estado['nome_condominio']}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'Cache-Control': 'no-store, max-age=0',
        },
    )


@app.post('/api/sessao/{sid}/salvar-decisoes')
def salvar_decisoes(sid: str, decisoes: Decisoes):
    """Salva decisoes parciais do usuario sem gerar o documento final.
    Permite que o usuario retome a revisao depois."""
    estado = _carregar_estado(sid)
    _aplicar_decisoes(estado, decisoes)
    R2, impacto = _recalcular_com_decisoes(sid, estado)
    _atualizar_resumo_calculado(estado, R2, impacto)
    db.salvar_estado(sid, json.dumps(estado, ensure_ascii=False, default=str))
    return {'ok': True, 'sessao_id': sid}


# ---------------------------------------------------------------------------
# Frontend estatico (build do React) — prod
# ---------------------------------------------------------------------------
_STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
if os.path.isdir(_STATIC):
    app.mount('/', StaticFiles(directory=_STATIC, html=True), name='frontend')
