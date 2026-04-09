import "../styles/clinical.css";

export interface KpiConfig {
  type: string;
  title: string;
  cards: { label: string; value_field: string; color?: string }[];
}

interface KpiCardTemplateProps {
  rows: Record<string, unknown>[];
  config: KpiConfig;
}

export default function KpiCardTemplate({ rows, config }: KpiCardTemplateProps) {
  if (!rows || rows.length === 0) {
    return <div className="empty-state">No data available.</div>;
  }

  // KPI data is typically one row with multiple columns
  const data = rows[0];

  return (
    <div className="chart-container">
      {config.title && (
        <h3 className="chart-container__title" style={{ marginBottom: 12 }}>{config.title}</h3>
      )}
      <div className="kpi-grid">
        {config.cards.map((card) => {
          const raw = data[card.value_field];
          const value = raw != null ? String(raw) : "—";

          return (
            <div key={card.value_field} className="kpi-card">
              <div className="kpi-card__value" style={card.color ? { color: card.color } : undefined}>
                {value}
              </div>
              <div className="kpi-card__label">{card.label}</div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
