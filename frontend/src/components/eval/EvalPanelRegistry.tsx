import { useMemo, useState } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { EvalPayload, ExperimentRun, TimeSeriesEvalSimulation } from '../../types'
import { TimeSeriesEvalChart } from '../TimeSeriesEvalChart'

interface Props {
  evalPayloads: EvalPayload[]
  runs: ExperimentRun[]
  activeRunIds: string[]
}

export function EvalPanelRegistry({ evalPayloads, runs, activeRunIds }: Props) {
  const [selectedSimId, setSelectedSimId] = useState(0)

  const activePayloads = useMemo(
    () => evalPayloads.filter((p) => activeRunIds.includes(p.jobId)),
    [evalPayloads, activeRunIds],
  )

  const timeSeriesPayloads = activePayloads.filter(
    (p) => p.schema === 'timeseries_overlay' || (Array.isArray(p.simulations) && p.simulations.length > 0),
  )
  const detectionPayloads = activePayloads.filter(
    (p) => p.schema === 'detection_metrics' || (Array.isArray(p.classes) && p.classes.length > 0),
  )
  const confusionPayload = activePayloads.find((p) => p.confusion_matrix?.labels?.length)

  const simulations = useMemo(() => {
    const map = new Map<number, TimeSeriesEvalSimulation>()
    for (const p of timeSeriesPayloads) {
      for (const sim of p.simulations ?? []) {
        let entry = map.get(sim.id_sim)
        if (!entry) {
          entry = {
            id_sim: sim.id_sim,
            r_ext: sim.r_ext,
            label: sim.label || `Series #${sim.id_sim}${sim.r_ext ? ` (r_ext=${sim.r_ext})` : ''}`,
            points: sim.time.map((t, idx) => ({
              t,
              true_A: Number((sim.true_A[idx] ?? 0).toFixed(4)),
            })),
          }
          map.set(sim.id_sim, entry)
        }
        for (let idx = 0; idx < entry.points.length && idx < sim.pred_A.length; idx++) {
          entry.points[idx][p.jobId] = Number(sim.pred_A[idx].toFixed(4))
        }
      }
    }
    return Array.from(map.values())
  }, [timeSeriesPayloads])

  if (activePayloads.length === 0) return null

  return (
    <div className="space-y-5">
      {simulations.length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <TimeSeriesEvalChart
            simulations={simulations}
            selectedSimId={selectedSimId || simulations[0].id_sim}
            onSelectSim={setSelectedSimId}
            runs={runs}
            activeRunIds={activeRunIds}
            height={250}
          />
        </div>
      )}

      {detectionPayloads.length > 0 && (
        <div className="grid gap-5 xl:grid-cols-2">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h3 className="mb-2 text-xs font-semibold text-slate-200">
              Detection Per-Class AP50 ({detectionPayloads[0].modelFamily})
            </h3>
            <ResponsiveContainer width="100%" height={240}>
              <BarChart data={detectionPayloads[0].classes ?? []}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="name" stroke="#64748b" fontSize={11} />
                <YAxis stroke="#64748b" fontSize={11} domain={[0, 1]} />
                <Tooltip
                  contentStyle={{ backgroundColor: '#0f172a', borderColor: '#334155', fontSize: '11px' }}
                />
                <Legend wrapperStyle={{ fontSize: '11px' }} />
                <Bar dataKey="ap50" name="AP@50" fill="#10b981" radius={[4, 4, 0, 0]} />
                <Bar dataKey="ap50_95" name="AP@50:95" fill="#38bdf8" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>

          {detectionPayloads[0].pr_curve?.length ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h3 className="mb-2 text-xs font-semibold text-slate-200">
                Precision-Recall Curve ({detectionPayloads[0].modelFamily})
              </h3>
              <ResponsiveContainer width="100%" height={240}>
                <LineChart data={detectionPayloads[0].pr_curve}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis dataKey="recall" stroke="#64748b" fontSize={11} />
                  <YAxis stroke="#64748b" fontSize={11} domain={[0, 1]} />
                  <Tooltip
                    contentStyle={{ backgroundColor: '#0f172a', borderColor: '#334155', fontSize: '11px' }}
                  />
                  <Line type="monotone" dataKey="precision" stroke="#a78bfa" strokeWidth={2} dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          ) : null}
        </div>
      )}

      {confusionPayload?.confusion_matrix && (
        <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h3 className="mb-3 text-xs font-semibold text-slate-200">
            Confusion Matrix ({confusionPayload.modelFamily})
          </h3>
          <table className="text-center text-[11px]">
            <thead>
              <tr>
                <th className="px-2 py-1 text-slate-500">True \ Pred</th>
                {confusionPayload.confusion_matrix.labels.map((lbl) => (
                  <th key={lbl} className="mono px-2.5 py-1 text-slate-300">
                    {lbl}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {confusionPayload.confusion_matrix.matrix.map((row, rIdx) => {
                const rowMax = Math.max(1, ...row)
                return (
                  <tr key={rIdx}>
                    <td className="mono px-2 py-1 text-left font-medium text-slate-300">
                      {confusionPayload.confusion_matrix!.labels[rIdx] ?? rIdx}
                    </td>
                    {row.map((val, cIdx) => {
                      const alpha = Math.max(0.08, Math.min(0.85, val / rowMax))
                      const bg = rIdx === cIdx ? `rgba(16,185,129,${alpha})` : `rgba(244,63,94,${alpha * 0.7})`
                      return (
                        <td
                          key={cIdx}
                          style={{ backgroundColor: bg }}
                          className="mono border border-slate-900 px-3 py-1.5 text-slate-100"
                        >
                          {val}
                        </td>
                      )
                    })}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
