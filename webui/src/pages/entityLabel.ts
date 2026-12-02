import type { BibleEntity } from "../api";

export interface EntityLabelParts {
  original: string;
  target: string | null;
  same: boolean;
}

type LabelEntity = Pick<BibleEntity, "canonical_form" | "current_decision">;

export function entityLabelParts(entity: LabelEntity): EntityLabelParts {
  const original = entity.canonical_form;
  const rawTarget = entity.current_decision?.target_form ?? null;
  const target = rawTarget && rawTarget.length > 0 ? rawTarget : null;
  return {
    original,
    target,
    same: target !== null && target === original,
  };
}

export function entityOptionLabel(entity: LabelEntity): string {
  const parts = entityLabelParts(entity);
  if (parts.target === null || parts.same) return parts.original;
  return `${parts.original} (${parts.target})`;
}
