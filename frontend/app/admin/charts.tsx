"use client";

import {
  Bar, BarChart, Cell, Pie, PieChart, ResponsiveContainer, Tooltip,
  XAxis, YAxis,
} from "recharts";

const TOOLTIP = {
  contentStyle: {
    background: "var(--color-card)",
    border: "1px solid var(--color-border-strong)",
    borderRadius: 10,
    fontSize: 12,
  },
  labelStyle: { color: "var(--color-text)" },
  itemStyle: { color: "var(--color-text-dim)" },
} as const;

const SLICE = { online: "#34d399", offline: "#4b4b55" } as const;
const BARS = ["#8b5cf6", "#b197fc", "#6366f1", "#a78bfa", "#7dd3fc"] as const;

function Panel({ title, sub, children }: {
  title: string; sub: string; children: React.ReactNode;
}) {
  return (
    <div className="card !p-0">
      <div className="border-b border-[var(--color-border)] px-4 py-3">
        <div className="text-[13px] font-semibold">{title}</div>
        <div className="text-[10.5px] text-[var(--color-text-faint)]">{sub}</div>
      </div>
      <div className="p-4">{children}</div>
    </div>
  );
}

/** Donut: connected vs disconnected devices across the platform. */
export function DeviceStatusChart({ online, offline }: {
  online: number; offline: number;
}) {
  const total = online + offline;
  const data = [
    { name: "Online", value: online },
    { name: "Offline", value: offline },
  ];
  return (
    <Panel title="Device availability" sub="Agents connected right now">
      <div className="relative h-[210px]">
        <ResponsiveContainer>
          <PieChart>
            <Pie data={data} dataKey="value" innerRadius={60}
              outerRadius={85} paddingAngle={3} stroke="none">
              <Cell fill={SLICE.online} />
              <Cell fill={SLICE.offline} />
            </Pie>
            <Tooltip {...TOOLTIP} />
          </PieChart>
        </ResponsiveContainer>
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-xl font-bold">{total}</span>
          <span className="text-[10px] text-[var(--color-text-faint)]">devices</span>
        </div>
      </div>
      <div className="mt-2 flex justify-center gap-5 text-[11px]">
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-[#34d399]" />
          Online ({online})
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full bg-[#4b4b55]" />
          Offline ({offline})
        </span>
      </div>
    </Panel>
  );
}

/** Horizontal bars: how much each feature is being used. */
export function FeatureUsageChart({ rows }: {
  rows: { name: string; count: number }[];
}) {
  return (
    <Panel title="Feature usage" sub="Totals across every account">
      <div className="h-[230px]">
        <ResponsiveContainer>
          <BarChart data={rows} layout="vertical"
            margin={{ left: 0, right: 12, top: 0, bottom: 0 }}>
            <XAxis type="number" hide />
            <YAxis type="category" dataKey="name" width={104}
              tick={{ fill: "var(--color-text-dim)", fontSize: 11 }}
              axisLine={false} tickLine={false} />
            <Tooltip {...TOOLTIP} cursor={{ fill: "rgba(255,255,255,0.03)" }} />
            <Bar dataKey="count" radius={[0, 6, 6, 0]} barSize={14}>
              {rows.map((_, i) => (
                <Cell key={i} fill={BARS[i % BARS.length]} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </Panel>
  );
}

/** Vertical bars: recent activity grouped by category. */
export function ActivityChart({ rows }: {
  rows: { name: string; count: number }[];
}) {
  return (
    <Panel title="Recent activity" sub="Events by category — latest entries">
      <div className="h-[230px]">
        <ResponsiveContainer>
          <BarChart data={rows}
            margin={{ left: -18, right: 4, top: 4, bottom: 0 }}>
            <XAxis dataKey="name"
              tick={{ fill: "var(--color-text-dim)", fontSize: 11 }}
              axisLine={false} tickLine={false} />
            <YAxis allowDecimals={false}
              tick={{ fill: "var(--color-text-faint)", fontSize: 10 }}
              axisLine={false} tickLine={false} />
            <Tooltip {...TOOLTIP} cursor={{ fill: "rgba(255,255,255,0.03)" }} />
            <Bar dataKey="count" radius={[6, 6, 0, 0]} barSize={26}
              fill="#8b5cf6" />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </Panel>
  );
}
