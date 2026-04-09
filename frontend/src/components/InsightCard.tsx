interface InsightCardProps {
  insight: string;
}

export default function InsightCard({ insight }: InsightCardProps) {
  if (!insight) return null;

  return (
    <div className="insight-card">
      <div className="insight-card__label">Insight</div>
      <p className="insight-card__text">{insight}</p>
    </div>
  );
}
