import type { Drive, System } from "../api";

const DRIVES = { hdd: "Hard drive", ssd: "SSD", network: "Network share", unknown: "Drive" };

export function driveLabel(drive: Drive): string {
  return drive.read_only ? `${DRIVES[drive.kind]}, read-only` : DRIVES[drive.kind];
}

export function toPatterns(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

export function SystemSelect({
  systems,
  value,
  label,
  onChange,
}: {
  systems: System[];
  value: string | null;
  label: string;
  onChange: (value: string | null) => void;
}) {
  return (
    <select aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">Detect system per folder</option>
      {systems.map((system) => (
        <option key={system.key} value={system.key}>
          {system.name}
        </option>
      ))}
    </select>
  );
}
