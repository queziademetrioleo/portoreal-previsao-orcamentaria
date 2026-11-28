import ItensManuais from './ItensManuais'
import { useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import type { ItemInad, ItemRevisao, LancamentoConta, Sessao } from '../types'
import { useDecisoes } from '../hooks/useDecisoes'
import { gerarRelatorio, type FormatoRelatorio } from '../api'
import { money } from '../utils/format'
import Header from './ui/Header'
import Card from './ui/Card'
import Button from './ui/Button'
import Badge from './ui/Badge'
import NumberBlock from './ui/NumberBlock'
import TabBar from './ui/TabBar'

/* ─── helpers ─────────────────────────── */

type Aba = 'relatorio' | 'extraordinarios' | 'ordinarias' | 'inadimplentes' | 'contas'

type LancamentoAuditavel = LancamentoConta & {
  deduzido: boolean
  status: string
}

function parseValor(value: string) {
  const n = Number(value.replace(',', '.'))
  return Number.isFinite(n) ? n : 0
}

function valorAtual(item: { valor: number; valor_editado?: number }) {
  return Number.isFinite(item.valor_editado) ? Number(item.valor_editado) : item.valor
}

/* ─── sub-componentes ─────────────────── */

function StatusBadge({ decisao }: { decisao: string }) {
  switch (decisao) {
    case 'aprovada':
      return <Badge label="Fora da previsão — gasto pontual" variant="danger" />
    case 'reprovada':
      return <Badge label="Na previsão — gasto recorrente" variant="success" />
    case 'abater':
      return <Badge label="Vai descontar da receita" variant="danger" />
    case 'ignorar':
      return <Badge label="Não descontar" variant="neutral" />
    default:
      return <Badge label="Aguardando sua decisão" variant="warning" />
  }
}

function EditorDespesa({
  item,
  onChange,
}: {
  item: ItemRevisao
  onChange: (patch: Partial<ItemRevisao>) => void
}) {
  return (
    <article className={`editor-card ${item.decisao === 'pendente' ? 'pending' : ''}`}>
      <div>
        <h3>{item.classe}</h3>
        <p className="meta">
          <span>{item.grupo}</span>
          <span>{item.data || 'Sem data'}</span>
          <span>{item.origem}</span>
          {item.n_meses !== null && <span>{item.n_meses} meses</span>}
        </p>
        {item.descricao && <p className="desc">{item.descricao}</p>}
        {item.motivo && <p className="note">{item.motivo}</p>}
      </div>

      <div className="editor-controls">
        <StatusBadge decisao={item.decisao} />

        <label className="editor-field">
          <span>Valor</span>
          <input
            type="number"
            min="0"
            step="0.01"
            value={valorAtual(item)}
            onChange={(e) => onChange({ valor_editado: parseValor(e.target.value) })}
          />
        </label>

        <label className="editor-field">
          <span>Nota</span>
          <textarea
            value={item.nota ?? ''}
            onChange={(e) => onChange({ nota: e.target.value })}
            placeholder="Explique o motivo da decisão."
          />
        </label>

        <div className="choice-row">
          <Button
            size="sm"
            variant={item.decisao === 'aprovada' ? 'primary' : 'secondary'}
            onClick={() => onChange({ decisao: 'aprovada' })}
          >
            É gasto pontual — tirar da previsão
          </Button>
          <Button
            size="sm"
            variant={item.decisao === 'reprovada' ? 'primary' : 'secondary'}
            onClick={() => onChange({ decisao: 'reprovada' })}
          >
            É gasto recorrente — manter na previsão
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => onChange({ decisao: 'pendente' })}
          >
            Decidir depois
          </Button>
        </div>
      </div>
    </article>
  )
}

function EditorInad({
  item,
  onChange,
}: {
  item: ItemInad
  onChange: (patch: Partial<ItemInad>) => void
}) {
  return (
    <article className={`editor-card ${item.critica ? 'pending' : ''}`}>
      <div>
        <h3>{item.unidade}</h3>
        <p className="meta">
          <span>{item.classe}</span>
          <span>Ref. {item.mes_ref}</span>
          <span>Venc. {item.vencimento || '—'}</span>
          <span>{item.meses_atraso} meses atraso</span>
          {item.ultima_parcela && <span>Última parcela: {item.ultima_parcela}</span>}
          {item.critica && <span>Crítica</span>}
        </p>
      </div>

      <div className="editor-controls">
        <StatusBadge decisao={item.decisao} />

        <label className="editor-field">
          <span>Valor</span>
          <input
            type="number"
            min="0"
            step="0.01"
            value={valorAtual(item)}
            onChange={(e) => onChange({ valor_editado: parseValor(e.target.value) })}
          />
        </label>

        <label className="editor-field">
          <span>Nota</span>
          <textarea
            value={item.nota ?? ''}
            onChange={(e) => onChange({ nota: e.target.value })}
            placeholder="Ex.: acordo de cobrança em andamento."
          />
        </label>

        <div className="choice-row">
          <Button
            size="sm"
            variant={item.decisao === 'abater' ? 'primary' : 'secondary'}
            onClick={() => onChange({ decisao: 'abater' })}
          >
            Descontar da receita
          </Button>
          <Button
            size="sm"
            variant={item.decisao === 'ignorar' ? 'primary' : 'secondary'}
            onClick={() => onChange({ decisao: 'ignorar' })}
          >
            Não descontar
          </Button>
        </div>
      </div>
    </article>
  )
}

/* ─── tela principal ──────────────────── */

export default function TelaRevisao({
  sessao,
  onVoltar,
}: {
  sessao: Sessao
  onVoltar: () => void
}) {
  const {
    itensManuais,
    salvarItensManuais,
    extra,
    setExtra,
    revisar,
    setRevisar,
    inad,
    setInad,
    lancamentos,
    decisoesLancamentos,
    decidirLancamento,
    vivo,
    calculando,
    aoVivo,
    buildPayload,
    inflacao,
    ultimoReajuste,
    setUltimoReajuste,
    recalcularAgora,
  } = useDecisoes(sessao)

  const [aba, setAba] = useState<Aba>('relatorio')
  const [gerando, setGerando] = useState(false)
  const [erro, setErro] = useState('')
  const [comFundo, setComFundo] = useState(true)
  // Item 7: "pelo menos X%" quando não precisa de reajuste e o fundo é preservado (José 27/11/2026)
  const [reajusteMinimo, setReajusteMinimo] = useState<string>(
    String(sessao.resumo.reajuste_fundo_preservado ?? 5).replace('.', ','))
  const [formato, setFormato] = useState<FormatoRelatorio>('pdf')
  const [modalGerarAberto, setModalGerarAberto] = useState(false)

  // Cenários com/sem fundo de reserva
  const cenarios = vivo.cenarios ?? sessao.resumo.cenarios
  const cenarioAtivo = cenarios ? (comFundo ? cenarios.com_fundo : cenarios.sem_fundo) : null
  const receitaAtual = cenarioAtivo ? cenarioAtivo.receita_anual : sessao.resumo.receita_anual

  const pendentes =
    extra.filter((i) => i.decisao === 'pendente').length +
    revisar.filter((i) => i.decisao === 'pendente').length
  const pendentesRevisar = revisar.filter((i) => i.decisao === 'pendente').length

  const removidos = [...decisoesLancamentos.values()].filter((decisao) => decisao === 'deduzir').length
  const removidoTotal = aoVivo.dedExtra + aoVivo.dedRev + aoVivo.dedLancamentos

  const updateExtra = (id: number, patch: Partial<ItemRevisao>) =>
    setExtra((prev) => prev.map((i) => (i.id === id ? { ...i, ...patch } : i)))
  const updateRevisar = (id: number, patch: Partial<ItemRevisao>) =>
    setRevisar((prev) => prev.map((i) => (i.id === id ? { ...i, ...patch } : i)))
  const updateInad = (id: number, patch: Partial<ItemInad>) =>
    setInad((prev) => prev.map((i) => (i.id === id ? { ...i, ...patch } : i)))

  const handleGerar = async () => {
    setGerando(true)
    setErro('')
    try {
      const payload = buildPayload()
      payload.com_fundo = comFundo
      const minimo = Number(reajusteMinimo.replace(',', '.'))
      if (Number.isFinite(minimo) && minimo >= 0 && minimo <= 100) payload.reajuste_fundo_preservado = minimo
      const arquivo = await gerarRelatorio(sessao.sessao_id, payload, formato)
      const url = URL.createObjectURL(arquivo)
      const link = document.createElement('a')
      link.href = url
      link.download = `Relatorio ${sessao.ano_previsao} - ${sessao.nome_condominio}.${formato}`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
      setModalGerarAberto(false)
    } catch (err: unknown) {
      setErro(err instanceof Error ? err.message : 'Erro ao gerar documento.')
    } finally {
      setGerando(false)
    }
  }

  const tabs: { id: Aba; label: string; count?: number; attention?: boolean }[] = [
    { id: 'relatorio', label: 'Visão geral' },
    { id: 'extraordinarios', label: 'Gastos pontuais', count: extra.length },
    {
      id: 'ordinarias',
      label: 'Gastos a revisar',
      count: pendentesRevisar,
      attention: pendentesRevisar > 0,
    },
    { id: 'inadimplentes', label: 'Inadimplência', count: inad.length },
    { id: 'contas', label: 'Contas calculadas', count: lancamentos.length },
  ]

  const lancamentosAuditaveis = useMemo<LancamentoAuditavel[]>(() => {
    return lancamentos.map((item) => {
      const decisao = decisoesLancamentos.get(item.id) ?? 'manter'
      const deduzido = decisao === 'deduzir'
      return {
        ...item,
        deduzido,
        status: deduzido
          ? 'Gasto extraordinário — deduzido'
          : decisao === 'pendente'
            ? 'Aguardando decisão'
            : 'Gasto recorrente — mantido',
      }
    })
  }, [lancamentos, decisoesLancamentos])

  const contasPorGrupo = useMemo(() => {
    const grupos = new Map<string, Map<string, LancamentoAuditavel[]>>()
    for (const item of lancamentosAuditaveis) {
      const classes = grupos.get(item.grupo) ?? new Map<string, LancamentoAuditavel[]>()
      classes.set(item.classe, [...(classes.get(item.classe) ?? []), item])
      grupos.set(item.grupo, classes)
    }
    return [...grupos.entries()]
      .map(([grupo, classes]) => ({
        grupo,
        classes: [...classes.entries()]
          .map(([classe, itens]) => ({
            classe,
            itens: itens.sort((a, b) => a.data.localeCompare(b.data)),
          }))
          .sort((a, b) => a.classe.localeCompare(b.classe)),
      }))
      .sort((a, b) => a.grupo.localeCompare(b.grupo))
  }, [lancamentosAuditaveis])

  return (
    <>
      <Header onHome={onVoltar} />

      <div className="page page-wide">
        {/* hero */}
        <section className="review-hero">
          <div>
            <p className="section-label">Revisão da previsão</p>
            <h1>
              {sessao.nome_condominio} — {sessao.ano_previsao}
            </h1>
            <p>
              Período base: {sessao.resumo.periodo?.[0]} a {sessao.resumo.periodo?.[1]}. Revise
              cada item antes de gerar o documento final.
            </p>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <Badge
              label={pendentes > 0 ? `${pendentes} pendências` : 'Tudo revisado'}
              variant={pendentes > 0 ? 'warning' : 'success'}
            />
            <Button
              variant="primary"
              onClick={() => setModalGerarAberto(true)}
              disabled={gerando || pendentes > 0}
            >
              {gerando ? 'Gerando...' : 'Gerar documento'}
            </Button>
          </div>
        </section>

        {erro && <div className="alert-error">{erro}</div>}
        <ItensManuais itens={itensManuais} salvar={salvarItensManuais} />

        {/* layout: sidebar + conteúdo */}
        <div className="review-layout">
          <aside className="review-sidebar">
            <Card padding="md" className="calculation-card">
              <header className="calculation-card-header">
                <div>
                  <span>Resumo da projeção</span>
                  <h2>Cálculo da previsão</h2>
                </div>
                <small className={calculando ? 'is-calculating' : ''} aria-live="polite">
                  {calculando ? 'Atualizando…' : 'Atualizado'}
                </small>
              </header>

              <section className="calculation-stage" aria-labelledby="calc-base-title">
                <div className="calculation-stage-title" id="calc-base-title">
                  <span>01</span>
                  <strong>Base e deduções</strong>
                </div>
                <div className="calculation-periods">
                  <div><span>Base anual</span><strong>{money(sessao.resumo.base_total)}</strong></div>
                  <div><span>Base mensal</span><strong>{money(sessao.resumo.base_total / 12)}</strong></div>
                </div>
                <div className="calculation-deduction">
                  <div><span>Extraordinários retirados</span><small>{removidos} lançamento{removidos === 1 ? '' : 's'}</small></div>
                  <div><strong>− {money(removidoTotal)}</strong><small>− {money(removidoTotal / 12)}/mês</small></div>
                </div>
              </section>

              <section className="calculation-stage" aria-labelledby="calc-adjust-title">
                <div className="calculation-stage-title" id="calc-adjust-title">
                  <span>02</span>
                  <strong>Subtotal e ajuste</strong>
                </div>
                <div className="calculation-periods subtotal-periods">
                  <div><span>Subtotal anual</span><strong>{money(vivo.subtotal)}</strong></div>
                  <div><span>Subtotal mensal</span><strong>{money(vivo.subtotal / 12)}</strong></div>
                </div>
                <div className="calculation-increase">
                  <span>Aumento previsto <b>{(inflacao * 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 })}%</b></span>
                  <strong>+ {money(vivo.total - vivo.subtotal)}</strong>
                </div>
              </section>

              <section className="calculation-total" aria-label="Total previsto">
                <span>03 · Total previsto</span>
                <div>
                  <p><small>Anual</small><strong>{calculando ? '…' : money(vivo.total)}</strong></p>
                  <p><small>Mensal</small><strong>{calculando ? '…' : money(vivo.total / 12)}</strong></p>
                </div>
              </section>

              <section className="calculation-revenue" aria-label="Receita estimada">
                <div className="calculation-stage-title">
                  <span>04</span>
                  <strong>Receita estimada</strong>
                </div>
                <div className="calculation-periods">
                  <div><span>Anual</span><strong>{money(receitaAtual)}</strong></div>
                  <div><span>Mensal</span><strong>{money(receitaAtual / 12)}</strong></div>
                </div>
                {vivo.impacto > 0 && (
                  <div className="calculation-default-impact">
                    <span>Impacto da inadimplência</span>
                    <strong>− {money(vivo.impacto)}/mês</strong>
                  </div>
                )}
              </section>

              <div className="calculation-action">
                <Button
                  size="sm"
                  variant="primary"
                  onClick={recalcularAgora}
                  disabled={calculando}
                  full
                >
                  {calculando ? 'Reanalisando com IA...' : '🔄 Recalcular (nova análise)'}
                </Button>
              </div>
            </Card>
          </aside>

          <section style={{ minWidth: 0 }}>
            <TabBar tabs={tabs} active={aba} onChange={(id) => setAba(id as Aba)} />

            {aba === 'relatorio' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <Card>
                  <h2 className="section-title">Relatório da revisão</h2>
                  <p className="section-desc">
                    Quantidade de gastos extraordinários retirados da previsão.
                  </p>
                  <div className="number-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))' }}>
                    <NumberBlock label="Itens extraordinários removidos" value={String(removidos)} />
                  </div>
                </Card>
                {(sessao.alertas_revisao?.length ?? 0) > 0 && (
                  <Card>
                    <h2 className="section-title">Confira antes de gerar o relatório</h2>
                    <p className="section-desc">Contas projetadas como parcela × 12 que merecem um olhar.</p>
                    <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 6 }}>
                      {sessao.alertas_revisao!.map((alerta) => (
                        <li key={alerta}>{alerta}</li>
                      ))}
                    </ul>
                  </Card>
                )}

              </div>
            )}

            {aba === 'extraordinarios' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
                  <div>
                    <h2 className="section-title">Gastos pontuais</h2>
                    <p className="section-desc">O sistema identificou esses gastos como fora da rotina. Se o gasto não vai se repetir no próximo ano, ele deve sair da previsão.</p>
                  </div>
                  <div className="choice-row">
                    <Button size="sm" variant="secondary" onClick={() => setExtra((prev) => prev.map((i) => ({ ...i, decisao: 'aprovada' })))}>
                      Todos são pontuais
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setExtra((prev) => prev.map((i) => ({ ...i, decisao: 'reprovada' })))}>
                      Todos são recorrentes
                    </Button>
                  </div>
                </div>
                {extra.length === 0 ? (
                  <p className="table-empty">Nenhum extraordinário detectado.</p>
                ) : (
                  extra.map((item) => (
                    <EditorDespesa key={item.id} item={item} onChange={(p) => updateExtra(item.id, p)} />
                  ))
                )}
              </div>
            )}

            {aba === 'ordinarias' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
                  <div>
                    <h2 className="section-title">Gastos a revisar</h2>
                    <p className="section-desc">Esses itens podem ou não se repetir. Analise cada um e decida se entra na previsão do próximo ano.</p>
                  </div>
                  <div className="choice-row">
                    <Button size="sm" variant="secondary" onClick={() => setRevisar((prev) => prev.map((i) => ({ ...i, decisao: 'reprovada' })))}>
                      Todos são recorrentes
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setRevisar((prev) => prev.map((i) => ({ ...i, decisao: 'aprovada' })))}>
                      Todos são pontuais
                    </Button>
                  </div>
                </div>
                {revisar.length === 0 ? (
                  <p className="table-empty">Nenhuma despesa ordinária pendente.</p>
                ) : (
                  revisar.map((item) => (
                    <EditorDespesa key={item.id} item={item} onChange={(p) => updateRevisar(item.id, p)} />
                  ))
                )}
              </div>
            )}

            {aba === 'inadimplentes' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
                  <div>
                    <h2 className="section-title">Inadimplência</h2>
                    <p className="section-desc">{sessao.inadimplencia_apurada === false || sessao.origem_sistema === 'group'
                      ? 'A inadimplência não foi apurada com os documentos disponíveis. Confira os avisos de importação.'
                      : sessao.sistemas?.includes('alma') || sessao.origem_sistema === 'misto'
                      ? 'Somente unidades que devem os três meses anteriores ao do relatório de inadimplência do Alma. Para cada unidade, entra somente a última taxa condominial vencida; débitos antigos do Condo21 não entram.'
                      : 'Apenas unidades com três ou mais meses consecutivos em atraso. Para cada unidade, entra somente a última taxa condominial vencida.'}</p>
                  </div>
                  <div className="choice-row">
                    <Button size="sm" variant="secondary" onClick={() => setInad((prev) => prev.map((i) => ({ ...i, decisao: 'abater' })))}>
                      Descontar todos da receita
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setInad((prev) => prev.map((i) => ({ ...i, decisao: 'ignorar' })))}>
                      Não descontar nenhum
                    </Button>
                  </div>
                </div>
                {inad.length === 0 ? (
                  <div className="empty">
                    <p>{sessao.inadimplencia_apurada === false || sessao.origem_sistema === 'group' ? 'Inadimplência não apurada.' : '✅ Nenhuma inadimplência registrada.'}</p>
                    <p style={{fontSize:14, color:'var(--text-secondary)', marginTop:4}}>
                      {sessao.inadimplencia_apurada === false || sessao.origem_sistema === 'group'
                        ? 'A ausência desta informação não comprova que o condomínio está em dia. Consulte as limitações dos relatórios enviados.'
                        : 'O condomínio está em dia. Esta aba pode ser ignorada.'}
                    </p>
                  </div>
                ) : (
                  inad.map((item) => (
                    <EditorInad key={item.id} item={item} onChange={(p) => updateInad(item.id, p)} />
                  ))
                )}
              </div>
            )}

            {aba === 'contas' && (
              <Card>
                <h2 className="section-title">Despesas por Grupo e Classe</h2>
                <p className="section-desc">
                  Veja cada lançamento que forma as contas. Apenas os itens marcados como gasto pontual são deduzidos da previsão.
                </p>
                <p className="audit-legend"><span className="audit-dot deducted" /> Gasto extraordinário — deduzido <span className="audit-dot kept" /> Gasto recorrente — mantido</p>
                {contasPorGrupo.length === 0 ? (
                  <p className="table-empty">Nenhum lançamento disponível para esta sessão.</p>
                ) : (
                  <div className="audit-groups">
                    {contasPorGrupo.map(({ grupo, classes }, index) => {
                      return (
                        <details className="audit-group" key={grupo} open={index === 0}>
                          <summary>
                            <span><strong>{grupo}</strong><small>{classes.length} classe{classes.length === 1 ? '' : 's'}</small></span>
                          </summary>
                          <div className="audit-classes">
                            {classes.map(({ classe, itens }) => (
                              <section className="audit-class" key={classe}>
                                <div className="audit-class-header">
                                  <div><strong>{classe}</strong><small>{itens.length} lançamento{itens.length === 1 ? '' : 's'}</small></div>
                                </div>
                                <div className="audit-table-wrap">
                                  <table className="audit-table">
                                    <colgroup>
                                      <col className="audit-col-date" />
                                      <col />
                                      <col className="audit-col-value" />
                                      <col className="audit-col-status" />
                                      <col className="audit-col-actions" />
                                    </colgroup>
                                    <thead><tr><th>Data</th><th>Descrição</th><th className="num">Valor pago</th><th>Status</th><th>Decisão</th></tr></thead>
                                    <tbody>{itens.map((item) => (
                                      <tr key={item.id} className={item.deduzido ? 'is-deducted' : ''}>
                                        <td data-label="Data">{item.data || '—'}</td>
                                        <td><strong>{item.descricao || 'Sem descrição'}</strong>{item.motivo && <small>{item.motivo}</small>}</td>
                                        <td className="num" data-label="Valor pago">{money(item.valor_pago)}</td>
                                        <td><span className={`audit-status ${item.deduzido ? 'deducted' : item.status === 'Aguardando decisão' ? 'pending' : 'kept'}`}>{item.status}</span></td>
                                        <td>
                                          <div className="audit-actions" role="group" aria-label={`Decisão para ${item.descricao || item.classe}`}>
                                            <button type="button" className={`audit-decision keep ${!item.deduzido && item.status !== 'Aguardando decisão' ? 'active' : ''}`} onClick={() => decidirLancamento(item.id, 'manter')} title="Manter como gasto recorrente" aria-label="Manter como gasto recorrente">✓</button>
                                            <button type="button" className={`audit-decision deduct ${item.deduzido ? 'active' : ''}`} onClick={() => decidirLancamento(item.id, 'deduzir')} title="Marcar como gasto extraordinário e deduzir" aria-label="Marcar como gasto extraordinário e deduzir">×</button>
                                          </div>
                                        </td>
                                      </tr>
                                    ))}</tbody>
                                  </table>
                                </div>
                              </section>
                            ))}
                          </div>
                        </details>
                      )
                    })}
                  </div>
                )}
              </Card>
            )}
          </section>
        </div>
      </div>
      {modalGerarAberto && createPortal(
        <div className="info-modal-overlay" onClick={() => !gerando && setModalGerarAberto(false)}>
          <div className="info-modal-box gerar-modal" role="dialog" aria-modal="true" aria-labelledby="gerar-relatorio-titulo" onClick={(e) => e.stopPropagation()}>
            <div className="info-modal-header">
              <strong id="gerar-relatorio-titulo">Gerar relatório</strong>
              <button type="button" className="info-modal-close" onClick={() => setModalGerarAberto(false)} disabled={gerando} aria-label="Fechar">×</button>
            </div>
            <p className="gerar-modal-intro">Confirme as informações que serão usadas no relatório antes de baixar o relatório.</p>
            <label className="gerar-modal-field">
              <span>Aumento Previsto (Salários, Tarifas, Serviços)</span>
              <div><strong>10%</strong> <small>(valor fixo)</small></div>
            </label>
            <label className="gerar-modal-field">
              <span>Último reajuste da taxa condominial</span>
              <input type="month" className="reajuste-input" value={ultimoReajuste} onChange={e => setUltimoReajuste(e.target.value)} aria-label="Mês e ano do último reajuste da taxa condominial" />
            </label>
            <fieldset className="gerar-modal-field gerar-modal-choice">
              <legend>Colocar fundo de reserva no relatório?</legend>
              <label><input type="radio" name="fundo-reserva" checked={comFundo} onChange={() => setComFundo(true)} /> Sim</label>
              <label><input type="radio" name="fundo-reserva" checked={!comFundo} onChange={() => setComFundo(false)} /> Não</label>
            </fieldset>
            {comFundo && (cenarios?.fundo_reserva_anual ?? 0) > 0 && (
              <label className="gerar-modal-field">
                <span>Reajuste sugerido se o fundo de reserva for preservado</span>
                <div>
                  <input type="text" inputMode="decimal" className="reajuste-input" style={{ width: '5rem' }}
                    value={reajusteMinimo} onChange={e => setReajusteMinimo(e.target.value.replace(/[^\d,.]/g, ''))}
                    aria-label="Percentual mínimo de reajuste sugerido quando o fundo de reserva é preservado" /> %
                  <small> (só entra no item 7 quando nenhum cenário precisa de reajuste; 0 = não sugerir)</small>
                </div>
              </label>
            )}
            <fieldset className="gerar-modal-field gerar-modal-choice">
              <legend>Formato do relatório</legend>
              <label><input type="radio" name="formato-relatorio" checked={formato === 'pdf'} onChange={() => setFormato('pdf')} /> PDF</label>
              <label><input type="radio" name="formato-relatorio" checked={formato === 'docx'} onChange={() => setFormato('docx')} /> Word (DOCX, editável)</label>
              <label><input type="radio" name="formato-relatorio" checked={formato === 'xlsx'} onChange={() => setFormato('xlsx')} /> Excel (XLSX, cálculos automáticos)</label>
            </fieldset>
            <div className="gerar-modal-actions">
              <Button variant="secondary" onClick={() => setModalGerarAberto(false)} disabled={gerando}>Cancelar</Button>
              <Button variant="primary" onClick={handleGerar} disabled={gerando}>{gerando ? 'Gerando...' : `Confirmar e baixar ${{ pdf: 'PDF', docx: 'Word', xlsx: 'Excel' }[formato]}`}</Button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </>
  )
}
