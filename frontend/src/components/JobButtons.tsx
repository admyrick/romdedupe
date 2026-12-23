import { Pause, Play, RotateCcw, X } from "lucide-react";
import { type Job, type JobAction, send } from "../api";
import { useAction } from "../hooks";
import { isFinished, mergeJobs, reload } from "../live";

const BUTTONS = {
  pause: { label: "Pause", icon: Pause },
  resume: { label: "Resume", icon: Play },
  retry: { label: "Retry", icon: RotateCcw },
  cancel: { label: "Cancel", icon: X },
} satisfies Record<JobAction, unknown>;

export function JobButtons({ job, compact = false }: { job: Job; compact?: boolean }) {
  const [act, busy] = useAction(async (action: JobAction) => {
    mergeJobs([await send<Job>("POST", `/jobs/${job.id}/${action}`)]);
  });
  const [dismiss, dismissing] = useAction(async () => {
    await send("POST", `/jobs/${job.id}/dismiss`);
    await reload();
  });
  return (
    <div className="buttons">
      {job.allowed_actions.map((action) => {
        const { label, icon: Icon } = BUTTONS[action];
        return (
          <button
            key={action}
            type="button"
            className={compact ? "icon-button" : "button"}
            disabled={busy}
            onClick={() => void act(action)}
            aria-label={`${label} ${job.title}`}
            title={label}
          >
            <Icon size={16} aria-hidden />
            {!compact && label}
          </button>
        );
      })}
      {job.state === "cancelling" && (
        <button type="button" className={compact ? "icon-button" : "button"} disabled title="Stopping">
          <X size={16} aria-hidden />
          {!compact && "Stopping..."}
        </button>
      )}
      {isFinished(job) && compact && (
        <button
          type="button"
          className="icon-button"
          disabled={dismissing}
          onClick={() => void dismiss()}
          aria-label={`Dismiss ${job.title}`}
          title="Dismiss"
        >
          <X size={16} aria-hidden />
        </button>
      )}
    </div>
  );
}
