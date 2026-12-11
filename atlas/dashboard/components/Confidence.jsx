// components/Confidence.jsx: a diagnosis's confidence as three signal bars plus the word.

import { confidenceLevel } from "../lib/incidents";

export default function Confidence({ value }) {
  if (!value) return <span className="muted">–</span>;
  const { bars, tone } = confidenceLevel(value);
  return (
    <span className={`confidence confidence-${tone}`}>
      <span className="signal" aria-hidden="true">
        {[1, 2, 3].map((n) => (
          <span key={n} className={n <= bars ? "on" : ""} style={{ height: `${4 + n * 4}px` }} />
        ))}
      </span>
      {value[0].toUpperCase() + value.slice(1)}
    </span>
  );
}
