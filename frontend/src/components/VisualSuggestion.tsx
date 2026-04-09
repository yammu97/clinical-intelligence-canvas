import { useState } from "react";
import { savePreference } from "../api/client";

type ViewMode = "chart" | "table";

interface VisualSuggestionProps {
  suggestion: string;
  suggestedType: string;
  columns: string[];
  onGenerate: (mode: ViewMode, chartType?: string) => void;
}

const CHART_OPTIONS: { type: string; label: string }[] = [
  { type: "stacked_bar", label: "Stacked Bar" },
  { type: "grouped_bar", label: "Grouped Bar" },
  { type: "line", label: "Line" },
  { type: "heatmap", label: "Heatmap" },
  { type: "scatter", label: "Scatter" },
];

export default function VisualSuggestion({
  suggestion,
  suggestedType,
  columns,
  onGenerate,
}: VisualSuggestionProps) {
  const [selected, setSelected] = useState<string>(suggestedType);

  const handleGenerate = () => {
    // Save preference if user chose differently from LLM suggestion
    if (selected !== suggestedType) {
      savePreference(columns, selected);
    }
    onGenerate("chart", selected);
  };

  return (
    <div className="visual-suggestion">
      <p className="visual-suggestion__text">{suggestion}</p>

      <div className="visual-suggestion__options">
        {CHART_OPTIONS.map((opt) => (
          <button
            key={opt.type}
            className={`visual-suggestion__option ${
              selected === opt.type
                ? "visual-suggestion__option--active"
                : "visual-suggestion__option--inactive"
            }`}
            onClick={() => setSelected(opt.type)}
          >
            {opt.label}
            {opt.type === suggestedType && selected !== opt.type && (
              <span className="visual-suggestion__suggested-dot" title="Suggested" />
            )}
          </button>
        ))}
        <button
          className={`visual-suggestion__option ${
            selected === "table"
              ? "visual-suggestion__option--active"
              : "visual-suggestion__option--inactive"
          }`}
          onClick={() => setSelected("table")}
        >
          Table
        </button>
      </div>

      <button
        className="visual-suggestion__generate"
        onClick={selected === "table" ? () => onGenerate("table") : handleGenerate}
      >
        Generate
      </button>
    </div>
  );
}
