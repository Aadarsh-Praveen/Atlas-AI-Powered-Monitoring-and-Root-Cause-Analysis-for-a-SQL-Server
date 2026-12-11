// components/StatusBadge.jsx: an incident's shown status as a coloured label with an icon. The
// colour and icon are hints only; the word is always there (readable without colour).

import { statusOf } from "../lib/format";
import { AlertIcon, CheckIcon, ClockIcon, DashedCircleIcon } from "./Icons";

const ICONS = { ok: CheckIcon, warn: DashedCircleIcon, bad: AlertIcon, info: ClockIcon };

export default function StatusBadge({ status }) {
  const { label, tone } = statusOf(status);
  const Icon = ICONS[tone];
  return (
    <span className={`badge badge-${tone}`}>
      {Icon ? <Icon size={15} /> : null}
      {label}
    </span>
  );
}
