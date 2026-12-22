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
import type { ExperimentRun } from '../types'

export function LossChart({
  runs,
  metricKey = 'val_loss',
  height = 220,
}: {
  runs: ExperimentRun[]
  metricKey?: string
  height?: number
}) {
  const withHistory = runs.filter((r) => r.history.length > 0)
  if (withHistory.length === 0) {
    return (
      <div className="flex h-40 items-center justify-center text-xs text-slate-500">
        No per-epoch metric history recorded for the selected runs yet.
      </div>
    )
  }

  const byEpoch = new Map<number, Record<string, number>>()
  for (const r of withHistory) {
    for (const pt of r.history) {
      const ep = Number(pt.epoch ?? 0)
      const val = pt[metricKey] ?? pt.val_loss ?? pt.train_loss
      if (typeof val !== 'number') continue
      const row = byEpoch.get(ep) ?? { epoch: ep }
      row[r.job_id] = val
      byEpoch.set(ep, row)
    }
  }
  const data = Array.from(byEpoch.values()).sort((a, b) => a.epoch - b.epoch)

  return (
    <div>
      <div className="mb-2 flex items-center justify-between">
        <h3 className="text-xs font-semibold text-slate-200">
          Training Progression ({metricKey})
        </h3>
        <span className="text-[11px] text-slate-500">{withHistory.length} run(s)</span>
      </div>
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={data}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
          <XAxis dataKey="epoch" stroke="#64748b" fontSize={11} />
          <YAxis stroke="#64748b" fontSize={11} />
          <Tooltip
            contentStyle={{
              backgroundColor: '#0f172a',
              borderColor: '#334155',
              fontSize: '11px',
            }}
          />
          <Legend wrapperStyle={{ fontSize: '11px' }} />
          {withHistory.map((r) => (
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
