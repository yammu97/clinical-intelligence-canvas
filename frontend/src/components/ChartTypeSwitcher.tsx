interface ChartTypeSwitcherProps {
  activeType: string;
  onChange: (chartType: string) => void;
}

const CHART_OPTIONS: { type: string; label: string }[] = [
  { type: "stacked_bar", label: "Stacked Bar" },
  { type: "grouped_bar", label: "Grouped Bar" },
  { type: "line", label: "Line" },
];

export default function ChartTypeSwitcher({
  activeType,
  onChange,
}: ChartTypeSwitcherProps) {
  const handleSwitch = (chartType: string) => {
    if (chartType === activeType) return;
    onChange(chartType);
  };

  return (
    <div className="chart-type-switcher">
      {CHART_OPTIONS.map((opt) => (
        <button
          key={opt.type}
          className={`chart-type-switcher__btn ${
            activeType === opt.type ? "chart-type-switcher__btn--active" : ""
          }`}
          onClick={() => handleSwitch(opt.type)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}
