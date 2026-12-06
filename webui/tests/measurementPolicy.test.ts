import { describe, expect, it } from "vitest";
import type { TranslationPolicy } from "../src/api";
import {
  DEFAULT_MEASUREMENT_POLICY,
  measurementPolicyChanged,
  measurementPolicyDraft,
  measurementPolicyPayload,
  measurementValues,
} from "../src/pages/measurementPolicy";

const POLICY: TranslationPolicy = {
  characters: "auto",
  organizations: "auto",
  places: "auto",
  measurements: {
    distance: "original",
    weight: "original",
    volume: "original",
    area: "original",
    speed: "original",
    temperature: "original",
  },
  times: "auto",
  origin: null,
  origin_title: null,
  confirmed_at: null,
};

describe("measurement policy helpers", () => {
  it("defaults every dimension to original", () => {
    expect(DEFAULT_MEASUREMENT_POLICY).toEqual({
      distance: "original",
      weight: "original",
      volume: "original",
      area: "original",
      speed: "original",
      temperature: "original",
    });
  });

  it("falls back to original when the stored policy has no measurements", () => {
    const legacy = {
      characters: "keep",
      organizations: "auto",
      places: "auto",
      origin: null,
      origin_title: null,
    } as unknown as TranslationPolicy;
    expect(measurementPolicyDraft(legacy)).toEqual(DEFAULT_MEASUREMENT_POLICY);
  });

  it("falls back per dimension when measurements is partial", () => {
    const partial = {
      ...POLICY,
      measurements: { distance: "metric" },
    } as unknown as TranslationPolicy;
    expect(measurementPolicyDraft(partial)).toEqual({
      ...DEFAULT_MEASUREMENT_POLICY,
      distance: "metric",
    });
  });

  it("detects a measurement change", () => {
    const draft = { ...DEFAULT_MEASUREMENT_POLICY, distance: "metric" as const };
    expect(measurementPolicyChanged(draft, POLICY)).toBe(true);
    expect(measurementPolicyChanged(DEFAULT_MEASUREMENT_POLICY, POLICY)).toBe(false);
  });

  it("sends exactly the six dimensions", () => {
    const draft = { ...DEFAULT_MEASUREMENT_POLICY, temperature: "celsius" as const };
    expect(measurementPolicyPayload(draft)).toEqual({
      distance: "original",
      weight: "original",
      volume: "original",
      area: "original",
      speed: "original",
      temperature: "celsius",
    });
  });

  it("restricts temperature to celsius/fahrenheit/original", () => {
    expect(measurementValues("temperature")).toEqual([
      "celsius",
      "fahrenheit",
      "original",
    ]);
    expect(measurementValues("distance")).toEqual([
      "metric",
      "imperial",
      "original",
    ]);
  });
});
