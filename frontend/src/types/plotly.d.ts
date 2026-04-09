declare namespace Plotly {
  type Data = Record<string, unknown>;
  type Layout = Record<string, unknown>;
  type Shape = Record<string, unknown>;
  type Annotations = Record<string, unknown>;
}

declare module "react-plotly.js" {
  import * as React from "react";

  interface PlotProps {
    data?: Plotly.Data[];
    layout?: Partial<Plotly.Layout>;
    config?: Record<string, unknown>;
    style?: React.CSSProperties;
    className?: string;
    useResizeHandler?: boolean;
  }

  const Plot: React.ComponentType<PlotProps>;
  export default Plot;
}
