import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { ExperimentRun, TimeSeriesEvalSimulation } from '../types'

export function TimeSeriesEvalChart({
  simulations,
  selectedSimId,
  onSelectSim,
  runs,
  activeRunIds,
  height = 250,
}: {
  simulations: TimeSeriesEvalSimulation[]
  selectedSimId: number
  onSelectSim: (id: number) => void
  runs: ExperimentRun[]
  activeRunIds: string[]
  height?: number
}) {
  if (simulations.length === 0) return null
  const current = simulations.find((s) => s.id_sim === selectedSimId) ?? simulations[0]
  const activeRuns = runs.filter((r) => activeRunIds.includes(r.job_id))

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-slate-200">
          Evaluation Time-Series Overlay (Optional Schema)
        </h3>
        <select
          value={current.id_sim}
          onChange={(e) => onSelectSim(Number(e.target.value))}
          className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200"
        >
          {simulations.map((s) => (
            <option key={s.id_sim} value={s.id_sim}>
              {s.label}
            </option>
          ))}
        </select>
      </div>
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={current.points}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
          <XAxis dataKey="t" stroke="#64748b" fontSize={11} />
          <YAxis stroke="#64748b" fontSize={11} />
          <Tooltip
            contentStyle={{
              backgroundColor: '#0f172a',
              borderColor: '#334155',
              fontSize: '11px',
            }}
          />
          <Legend wrapperStyle={{ fontSize: '11px' }} />
          <Line
            type="monotone"
            dataKey="true_A"
            name="Ground Truth"
            stroke="#e2e8f0"
            strokeDasharray="4 4"
            strokeWidth={2}
            dot={false}
          />
          {activeRuns.map((r) => (
            <Line
              key={r.job_id}
              type="monotone"
              dataKey={r.job_id}
              name={`${r.model_family} (${r.job_id.slice(-6)})`}
              stroke={r.color}
              strokeWidth={2}
              dot={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}
