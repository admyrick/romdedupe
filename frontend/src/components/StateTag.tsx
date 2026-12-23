import {
  Ban,
  Check,
  CircleStop,
  Clock,
  Hourglass,
  LoaderCircle,
  type LucideIcon,
  Pause,
  RotateCw,
  TriangleAlert,
} from "lucide-react";
import type { JobState } from "../api";

/** One name, icon and colour per state, used everywhere. Colours are in styles.css. */
const STATES: Record<JobState, { label: string; icon: LucideIcon }> = {
  queued: { label: "Queued", icon: Clock },
  running: { label: "Running", icon: LoaderCircle },
  pausing: { label: "Pausing...", icon: Hourglass },
  paused: { label: "Paused", icon: Pause },
  cancelling: { label: "Stopping...", icon: CircleStop },
  cancelled: { label: "Cancelled", icon: Ban },
  resuming: { label: "Resuming", icon: RotateCw },
  failed: { label: "Failed", icon: TriangleAlert },
  done: { label: "Done", icon: Check },
};

export function StateTag({ state }: { state: JobState }) {
  const { label, icon: Icon } = STATES[state];
  return (
    <span className="state" data-state={state}>
      <Icon size={15} aria-hidden />
      {label}
    </span>
  );
}
